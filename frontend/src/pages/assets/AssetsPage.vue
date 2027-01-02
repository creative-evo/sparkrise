<script setup lang="ts">
/**
 * P-004 品牌素材背景库 —— 按原型 `docs/materials/SparkRise(2).html:1275-1379` 重做。
 *
 * 原型区块顺序（不能变）：
 *   页头 → 品牌/项目 chip 条 → 4 张统计卡 → 商品链接提取条
 *   → 左右两栏（左：项目素材面板 / 右：粘性详情面板）
 *   → 数字人管理 → 解析任务列表
 *
 * ## 数据从哪来（不编造）
 *
 * - **catalog 查询**：`GET /asset/assets?limit=200` + 当前选中的
 *   `business_node_id`（含子树）。分类计数、项目标签、解析任务表、状态细分都基于它。
 *   单页上界 200 是契约硬限（传 201 直接 422），所以它只是**抽样**：
 *   「共 N 个」读节点接口的 `asset_count`（子树、不截断），>200 条时界面另标
 *   「细分基于最近 200 条」——两条数字口径都说清，不互相冒充。
 * - **列表查询**：`GET /asset/assets` 带 `asset_type` / `status` / `tag` /
 *   `business_node_id`。这四个参数后端**下推到 SQL**（`assets.py`），所以
 *   切分类 / 切状态是**真重查**，不是前端挑数据。
 * - **搜索**：后端**没有 `q` 参数**（`AS-15 /search` 是另一条未实现的检索
 *   接口）。所以搜索只对**已加载**的素材做本地匹配，界面注明范围。
 * - **品牌 / 项目**：品牌来自 `GET /asset/brands`（需 `brand_profile`）；
 *   项目 = `node_type_code === 'project'` 的节点（品牌节点的子节点），选中后作为
 *   `business_node_id` 过滤 / 统计（覆盖子树）。品牌**不能**过滤列表——
 *   后端列表没有 `brand_id` 参数。
 *
 * ## 两个「不许假装成功」
 *
 * 1. 商品链接提取：后端没有提取接口（缺口 P1-8）→ 按钮禁用 + 行内说明。
 * 2. 以图搜图：`POST /ai/search` 明确 501 → 开关只说明依赖，不改结果。
 *
 * 解析重试**不再**属于这一节：它原来因为「后端没有重试接口」被禁用，
 * 实际上 `AS-16` 入库接单就是解析入口，重放一次即可（见下方
 * 「解析重试：重放 AS-16」）。按钮真的会发请求，也会如实显示每条的受理/失败。
 *
 * 多级标签（`AS-06`/`AS-07` 分类树，DDL 注释原文就是「素材分类与标签树」）
 * 就地开面板，不再跳 `/brands`（那条链接是死路，台账 `UE-tag-01`）。
 *
 * 回收站（`AS-14`）：`AS-13` 现支持 `soft` / `purge` / `restore` 三种 mode，
 * 所以每行有「恢复」与「彻底删除」两个按钮，都走二次确认
 * （`restore` 由后端 `UE-asset-04` 补上；此前那句「暂不支持恢复」已删除）。
 * 另有原型 `emptyRecycle` 的「清空回收站」：`POST /recycle-bin/clear-requests`，
 * 弹窗内就地二次确认，结果如实显示「清了几条 / 跳过几条」，失败给服务端原因。
 *
 * ## 防 400：所有查询 `enabled: !!libraryId`
 *
 * `/brands` 页踩过的真实缺陷：登录后直达时范围还没恢复就发了一次无
 * `library_id` 的请求，后端 400，首屏闪一次错误态。这里**每一个**素材 /
 * 品牌 / 头像 / 回收站查询都要求 `session.libraryId` 非空。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, onBeforeRouteLeave, useRoute } from 'vue-router'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import { CAPABILITY } from '@/shared/api/types'
import type {
  AssetDeletedView,
  AssetView,
  AvatarView,
  BrandView,
  BusinessNodeView,
  CategoryDeletedView,
  CategoryView,
  IngestAcceptedView,
  Page,
  Revision,
} from '@/shared/api/types'
import { UploadPanel, formatBytes, useUploadQueue } from '@/features/upload-asset'
import { listAllBusinessNodes } from '@/features/manage-business-tree/api'
import { brandLabel as brandLabelOf, projectLabel } from '@/features/brand-context/labels'
import { BrandPageLimitError, listAllBrands } from '@/features/brand-context/listBrands'
import { useBrandProjectStore } from '@/features/brand-context/store'
import { toIsoWithTimezone, toLocalDateTimeValue } from '@/pages/avatars/avatarRules'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

import AssetCard from './AssetCard.vue'
import AssetInspector from './AssetInspector.vue'
import {
  CAT_TABS,
  STATUS_OPTIONS,
  assetName,
  is3d,
  isAvatar,
  matchText,
  statusLabel,
  statusTone,
  tagText,
  typeLabel,
} from './display'

const route = useRoute()
const session = useSessionStore()
const context = useContextStore()
const queryClient = useQueryClient()

const canManage = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
const canBrand = computed(() => session.hasCapability(CAPABILITY.BRAND_PROFILE))
const hasLibrary = computed(() => Boolean(session.libraryId))

/** 所有请求共用的开关：范围未恢复前一个都不发（防 400）。 */
const scopeReady = computed(() => session.authenticated && hasLibrary.value)

// ---------------------------------------------------------------------------
// 筛选与本地交互状态
// ---------------------------------------------------------------------------

/**
 * 初始项目筛选：从 `/brands` 的「进入素材库 →」带过来的 `business_node_id`。
 *
 * 只在这里读一次 query 作为初值——之后筛选完全由 chip 控制，
 * 不再回写 URL（`/assets` 的筛选状态一直只存在页面里，这次也不改那套约定）。
 * 非字符串（`?business_node_id=&x=1` 这类数组/空值）一律当没给。
 */
const initialBusinessNodeId =
  typeof route.query.business_node_id === 'string' ? route.query.business_node_id : ''

/**
 * 当前品牌 / 当前项目与顶栏（`GlobalBrandBar`）共用同一份选择态。
 *
 * 为什么不放在本文件的 `ref` 里：顶栏在 `AppShell` 里、所有业务页都在，它显示
 * 的「品牌 › 项目 · N 素材」必须与页面的品牌下拉 / 项目 chip 指向同一个对象，
 * 否则就是「顶栏说 A、列表筛 B」。选择态本身不是会话范围（`AC-05` 不认 brand /
 * project 维度），所以只进 `useBrandProjectStore`，不进 session。
 */
const brandCtx = useBrandProjectStore()

// 换库作废旧选择（幂等）
watch(() => session.libraryId, (libraryId) => brandCtx.bindLibrary(libraryId), {
  immediate: true,
})

const filters = reactive({
  assetType: '',
  status: '',
  tag: '',
  businessNodeId: initialBusinessNodeId,
})


// 项目选择同步给顶栏（顶栏只读，不会反向改这里；初值来自 `?business_node_id=`）
watch(
  () => filters.businessNodeId,
  (nodeId) => brandCtx.setSelectedProject(nodeId),
  { immediate: true },
)

const filtersActive = computed(() =>
  Boolean(filters.assetType || filters.status || filters.tag || filters.businessNodeId || searchApplied.value),
)

function resetFilters(): void {
  filters.assetType = ''
  filters.status = ''
  filters.tag = ''
  filters.businessNodeId = ''
  searchText.value = ''
  searchApplied.value = ''
}

/** 搜索输入（250ms 防抖后再参与过滤，避免每敲一个字就重算一遍）。 */
const searchText = ref('')
const searchApplied = ref('')
let searchTimer: ReturnType<typeof setTimeout> | null = null

watch(searchText, (value) => {
  if (searchTimer !== null) {
    clearTimeout(searchTimer)
  }
  searchTimer = setTimeout(() => {
    searchApplied.value = value.trim().toLowerCase()
  }, 250)
})

const viewMode = ref<'grid' | 'list'>('grid')
const visualSearch = ref(false)
const showRecycle = ref(false)

/** 统计卡 = 状态筛选（原型 `:1258-1274`，点它是切筛选不是装饰）。 */
const STAT_CARDS = [
  { key: '', label: '项目素材总数', dot: '#6c4cf6' },
  { key: 'ready', label: '已入 RAG 向量库', dot: '#1ea87b' },
  { key: 'pending', label: '待解析', dot: '#e8992d' },
  { key: 'failed', label: '解析失败（需处理）', dot: '#e25252' },
] as const

// ---------------------------------------------------------------------------
// catalog：统计 / 分类计数 / 项目标签 / 解析任务表
// ---------------------------------------------------------------------------

/** 单次上限 200（`31` §1 ListQuery 上界），够撑起统计又不至于拖慢首屏。 */
const CATALOG_LIMIT = 200

/**
 * 列表实际下推的节点：选了具体项目用项目；没选项目但选了品牌，用**品牌节点**
 * （后端 `business_node_id` 按闭包子树过滤，= 该品牌下全部项目素材）。
 * 之前「全部项目」时完全不带节点 → 选中 b 品牌（没素材）仍列出 a 品牌素材。
 */
const listBusinessNodeId = computed<string>(() => {
  if (filters.businessNodeId) {
    return filters.businessNodeId
  }
  // `selectedBrandId` 只从品牌列表回填（等于品牌节点 node_id）；无需再依赖 brandsQuery，
  // 这样 queryKey 能在 setup 期安全求值。
  return brandCtx.selectedBrandId || ''
})

const catalogQuery = useQuery({
  /**
   * `queryKey` 必须带 `businessNodeId`：统计范围跟着项目走，key 里没有它
   * 就会沿用上一个项目的缓存，切项目后数字不变（BUG-002 的另一半）。
   */
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'catalog', session.libraryId, listBusinessNodeId.value),
  ),
  /**
   * 统计口径 = **当前选中的项目**（后端 `business_node_id` 是含子树语义，
   * `assets.py:440`），所以「共 N 个」与列表里的「当前显示 M 个」不再互相矛盾。
   * 不选项目时才是全库口径。
   */
  queryFn: ({ signal }) =>
    api.get<Page<AssetView>>('/api/v1/asset/assets', {
      query: {
        library_id: session.libraryId,
        business_node_id: listBusinessNodeId.value || undefined,
        limit: CATALOG_LIMIT,
      },
      signal,
    }),
  enabled: scopeReady,
})

const catalog = computed<AssetView[]>(() => catalogQuery.data.value?.items ?? [])

/**
 * 「共 N 个」的数据源：当前范围节点的 `asset_count`（子树内**未删除**素材数，含自身）。
 *
 * 为什么不数 `catalog.length`：`/assets` 的单页上界是契约硬限
 * （`pagination.py: MAX_PAGE_SIZE = 200`，传 201 直接 422），所以 >200 条时
 * 「共 N 个」必然少算——这跟 BUG-002 的「口径错」是同一族缺陷（同屏数字互相
 * 矛盾），不能修一个冒一个。`asset_count` 是查询期算的，不截断。
 *
 * 范围：选中项目 → 该项目节点；未选项目 → 库根节点（等价全库活跃素材数，
 * 不用再拉一次全库列表）。节点还没读到时退回已加载条数，不假装知道更多。
 */
const scopedNode = computed<BusinessNodeView | null>(() => {
  if (filters.businessNodeId) {
    return nodes.value.find((node) => node.node_id === filters.businessNodeId) ?? null
  }
  // 未选具体项目时跟随当前品牌节点（与列表的 listBusinessNodeId 同口径）：
  // 之前这里固定回退 rootNode（全库）→ 选「无素材的品牌」数字卡还显示全库/别的品牌的素材数。
  const brandId = brandCtx.selectedBrandId
  if (brandId) {
    const brandNode = nodes.value.find((node) => node.node_id === brandId)
    if (brandNode) {
      return brandNode
    }
  }
  return rootNode.value
})

const scopedAssetCount = computed(() =>
  scopedNode.value ? scopedNode.value.asset_count : catalog.value.length,
)

/** 素材数超过单页上界 → `catalog` 只是抽样，状态/类型细分必须标注取样范围。 */
const statsSampled = computed(() => scopedAssetCount.value > CATALOG_LIMIT)

const stats = computed(() => ({
  // 总数走 `asset_count`（不截断）；下面三个细分只能从 `catalog`（前 200 条）数
  total: scopedAssetCount.value,
  ready: catalog.value.filter((asset) => asset.status === 'ready').length,
  pending: catalog.value.filter((asset) => asset.status === 'pending').length,
  failed: catalog.value.filter((asset) => asset.status === 'failed').length,
}))

function statValue(key: string): number {
  if (key === 'ready') {
    return stats.value.ready
  }
  if (key === 'pending') {
    return stats.value.pending
  }
  if (key === 'failed') {
    return stats.value.failed
  }
  return stats.value.total
}

/** 分类计数：与列表同口径（`model3d` 把 `3d` 和 `angles_3d` 也算进去）。 */
function catCount(value: string): number {
  if (!value) {
    // 「全部」必须与页头「共 N 个」同一个数，否则 >200 条时两处当场打架
    return scopedAssetCount.value
  }
  if (value === 'model3d') {
    return catalog.value.filter((asset) => is3d(asset)).length
  }
  return catalog.value.filter((asset) => asset.asset_type === value).length
}

/** 项目标签全集：从已加载素材里汇总（详情面板的可勾选 chip 候选也用它）。 */
const projectTagPool = computed(() => {
  const set = new Set<string>()
  for (const asset of catalog.value) {
    for (const tag of asset.project_tags) {
      set.add(tag)
    }
  }
  return [...set]
})

/** 筛选条最多展示 14 个（原型 `tag-filter-bar`），多了会挤成两行。 */
const projectTags = computed(() => projectTagPool.value.slice(0, 14))

// ---------------------------------------------------------------------------
// 列表（游标分页；四个筛选参数都下推 SQL）
// ---------------------------------------------------------------------------

const listQuery = useInfiniteQuery({
  queryKey: computed(() =>
    scopedQueryKey(
      context.scopeKey,
      'asset',
      'list',
      session.libraryId,
      filters.assetType,
      filters.status,
      filters.tag,
      listBusinessNodeId.value,
    ),
  ),
  queryFn: ({ pageParam, signal }) =>
    api.get<Page<AssetView>>('/api/v1/asset/assets', {
      query: {
        library_id: session.libraryId,
        cursor: pageParam,
        limit: 24,
        asset_type: filters.assetType || undefined,
        status: filters.status || undefined,
        tag: filters.tag || undefined,
        business_node_id: listBusinessNodeId.value || undefined,
      },
      signal,
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage: Page<AssetView>) => lastPage.next_cursor,
  enabled: scopeReady,
})

const loadedAssets = computed<AssetView[]>(
  () => listQuery.data.value?.pages.flatMap((page) => page.items) ?? [],
)

/** 搜索只在已加载集合上生效（后端无 `q` 参数），界面里注明范围。 */
const visibleAssets = computed(() =>
  searchApplied.value
    ? loadedAssets.value.filter((asset) => matchText(asset).includes(searchApplied.value))
    : loadedAssets.value,
)

const listError = computed(() => {
  const value = listQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const isEmpty = computed(
  () => !listQuery.isPending.value && !listError.value && visibleAssets.value.length === 0,
)

// ---------------------------------------------------------------------------
// 分类（`AS-06`）：详情面板要按 `category_id` 显示分类名
// ---------------------------------------------------------------------------

/** 单页上限 200 / 翻页硬上限 20：超过就报错，不静默截断（少几个分类更难发现）。 */
const CATEGORY_PAGE_LIMIT = 200
const CATEGORY_MAX_PAGES = 20

async function fetchAllCategories(signal?: AbortSignal): Promise<CategoryView[]> {
  const out: CategoryView[] = []
  let cursor: string | null = null
  for (let page = 0; page < CATEGORY_MAX_PAGES; page += 1) {
    const result: Page<CategoryView> = await api.get<Page<CategoryView>>('/api/v1/asset/categories', {
      query: { library_id: session.libraryId, cursor, limit: CATEGORY_PAGE_LIMIT },
      signal,
    })
    out.push(...result.items)
    cursor = result.next_cursor
    if (cursor === null) {
      return out.sort(
        (a, b) =>
          a.sort_order - b.sort_order ||
          a.name.localeCompare(b.name, 'zh-Hans-CN') ||
          a.category_id.localeCompare(b.category_id),
      )
    }
  }
  throw new Error(`分类超过 ${CATEGORY_MAX_PAGES} 页仍未取完，已中止（避免静默少数据）`)
}

const categoriesQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'categories', session.libraryId),
  ),
  queryFn: ({ signal }) => fetchAllCategories(signal),
  enabled: scopeReady,
})

const categories = computed<CategoryView[]>(() => categoriesQuery.data.value ?? [])

// ---------------------------------------------------------------------------
// 品牌 / 项目
// ---------------------------------------------------------------------------

const brandsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'brands', session.libraryId)),
  // 与 useBrandProjectData 共用 listAllBrands：同一 queryKey 必须返回同一形状（数组），
  // 否则共享缓存里谁先挂载谁赢，另一处拿到 Page 对象会崩（见 listBrands.ts）。
  queryFn: ({ signal }) => listAllBrands(session.libraryId, signal),
  // 品牌档案是独立能力：没 brand_profile 就不发请求（否则 403 被误读成「没有品牌」）
  enabled: computed(() => scopeReady.value && canBrand.value),
})

const brands = computed<BrandView[]>(() => brandsQuery.data.value ?? [])



/**
 * 当前选中的品牌。下拉里没有「全部品牌」这一档，所以只要库里有品牌，
 * 这个值就必须是某个具体品牌——右侧「品牌档案」靠它决定显示谁的档案。
 *
 * 读写 `useBrandProjectStore`（computed 适配）：顶栏与页面看的是同一份选择。
 */
const selectedBrandId = computed({
  get: () => brandCtx.selectedBrandId,
  set: (value: string) => brandCtx.setSelectedBrand(value),
})



watch(
  brands,
  (list) => {
    if (!brandsQuery.data.value) return
    if (list.some((brand) => brand.brand_id === selectedBrandId.value)) {
      return
    }
    // 默认（或原选中品牌被删/换库后）回落到第一个品牌，保证「品牌档案」始终有对象
    selectedBrandId.value = list[0]?.brand_id ?? ''
  },
  { immediate: true },
)

const selectedBrand = computed<BrandView | null>(
  () => brands.value.find((brand) => brand.brand_id === selectedBrandId.value) ?? null,
)

/**
 * 选中品牌对应的业务节点：品牌真实名称在节点 `display_name`（档案表没有 name 列），
 * 右侧「品牌档案」的名称输入框靠它兜底。
 *
 * 与 `projectGroups` 找品牌节点是**同一个数据源**（都来自 `nodesQuery`），
 * 所以下拉、分组、档案里的品牌名不会出现两套说法。
 */
const selectedBrandNode = computed<BusinessNodeView | null>(
  () => nodes.value.find((node) => node.node_id === selectedBrand?.value?.brand_id) ?? null,
)

/**
 * 当前选中品牌下的项目节点——产品级三字段（图片视图 / 价格 / 消费场景）在
 * `asset_product_profile` 里，主键是项目 `node_id`，所以这是它们的唯一合法落点。
 * 品牌下没有项目时为空数组，右侧「品牌档案」据此把这三项置灰（与 `BrandsPage`
 * 的 `formProjectNodes` 同一规则）。
 */
const selectedBrandProjects = computed<BusinessNodeView[]>(() => {
  const brandId = selectedBrand.value?.brand_id
  if (!brandId) {
    return []
  }
  return nodes.value.filter(
    (node) => node.node_type_code === 'project' && node.parent_node_id === brandId,
  )
})

/**
 * 品牌展示名：真实名称在业务节点的 `display_name`。
 *
 * `asset_brand_profile` 没有 name 列（实测两行 `logo_rules` 都是 `{}`、`slogan` 为
 * NULL），所以只读 `logo_rules.name` 会一律显示成「品牌 1 / 品牌 2」——用户根本分不清
 * 自己选的是哪个品牌。回落顺序：节点 `display_name` → `logo_rules.name` → 「品牌 N」。
 *
 * 实现已抽到 `features/brand-context/labels`（顶栏用同一份，避免两处兜底漂移）；
 * 这里保留同名包装，模板里的 `brandLabel(brand, index)` 调用点不用改。
 */
const brandLabel = (brand: BrandView, index: number): string =>
  brandLabelOf(brand, index, nodes.value)

const selectedBrandLabel = computed(() => {
  const index = brands.value.findIndex((brand) => brand.brand_id === selectedBrandId.value)
  const brand = brands.value[index]
  // 下拉里没有「全部品牌」：只有库里一个品牌都没有时才会走到这里
  return brand ? brandLabel(brand, index) : '当前品牌'
})

/**
 * 「项目素材」面板头里的范围文案（`{范围} · 共 N 个，当前显示 M 个`）。
 *
 * 现在列表/统计都按 `listBusinessNodeId`（选了具体项目→项目节点；未选项目→
 * 当前**品牌节点**子树）过滤，所以文案与范围必须一致：未选项目时显示
 * 「{品牌名} · 全部项目（按品牌过滤）」；库里没有品牌档案时只说「全部项目」。
 */
const scopeLine = computed(() => {
  if (filters.businessNodeId) {
    const node = nodes.value.find((item) => item.node_id === filters.businessNodeId)
    // 品牌节点（品牌页「全部素材」入口）：后端 `business_node_id` 是闭包子树，
    // 品牌节点即该品牌下全部项目的素材，与具体项目过滤要分开说。
    if (node?.node_type_code === 'brand') {
      const brandName = node.display_name?.trim() || selectedBrandLabel.value
      return `${brandName} · 已按品牌过滤（含该品牌下所有项目）`
    }
    // 品牌还没跟上（如从品牌页直接带 ?business_node_id= 进来、品牌列表后到），
    // 用所选项目**自己的父品牌**兜底，避免「A 品牌 · 但列表是 B 品牌的项目」。
    const parentBrand = nodes.value.find((item) => item.node_id === node?.parent_node_id)
    const brandName = parentBrand?.display_name?.trim() || selectedBrandLabel.value
    return `${brandName} · 已按项目过滤`
  }
  // 未选具体项目：列表/统计按当前品牌节点子树过滤（见 listBusinessNodeId）
  return brands.value.length > 0
    ? `${selectedBrandLabel.value} · 全部项目（按品牌过滤）`
    : '全部项目'
})

const brandUnavailableReason = computed(() => {
  if (!canBrand.value) {
    return '当前角色没有品牌档案能力，无法读取 / 保存品牌档案。'
  }
  if (brandsQuery.error.value) {
    return brandsQuery.error.value instanceof BrandPageLimitError
      ? `读取品牌档案失败：${brandsQuery.error.value.message}`
      : '读取品牌档案失败，请稍后重试。'
  }
  if (brands.value.length === 0) {
    return '当前素材库还没有品牌档案，可去「品牌」页新建。'
  }
  return undefined
})

const nodesQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', session.libraryId ?? '-'),
  ),
  queryFn: ({ signal }) => listAllBusinessNodes(session.libraryId, signal),
  enabled: computed(() => scopeReady.value && canManage.value),
})

const nodes = computed<BusinessNodeView[]>(() => nodesQuery.data.value ?? [])

/**
 * 品牌与「选中的项目」必须互相对得上。两种情况处理不同：
 *
 * 1. **深链进来**（品牌页「进入素材库 →」带 `?business_node_id=`）：品牌要跟
 *    项目走——否则下拉显示第一个品牌、项目 chip 却是另一个品牌的项目。
 * 2. **用户自己切了品牌**：原项目已不在该品牌下 → 把项目重置为「全部项目」。
 *    不重置的话上传落点与「共 N 个」会指向一个用户看不见的节点。
 *
 * 用 `brandPickedByUser` 区分这两者：单看「对不上」无法判断该让谁让路。
 */
const brandPickedByUser = computed({
  get: () => brandCtx.brandPickedByUser,
  set: (value: boolean) => brandCtx.setBrandPickedByUser(value),
})

watch(
  [() => filters.businessNodeId, selectedBrandId, nodes, brands],
  () => {
    // 节点还没读到时不要判断：会把 URL 带进来的项目提前清掉
    if (!nodesQuery.isSuccess.value) {
      return
    }
    const nodeId = filters.businessNodeId
    if (!nodeId) {
      return
    }
    const project = nodes.value.find((node) => node.node_id === nodeId)
    // 品牌节点：品牌页「全部素材」带的 `?business_node_id=<brand_id>`。只收窄品牌下拉，
    // 不再往下走「按项目父级对齐品牌」那段（否则会把品牌当成项目）。
    if (project?.node_type_code === 'brand') {
      selectedBrandId.value = nodeId
      return
    }
    if (!project || project.node_type_code !== 'project') {
      filters.businessNodeId = ''
      return
    }
    const parentId = project.parent_node_id
    if (!parentId || !brands.value.some((brand) => brand.brand_id === parentId)) {
      return
    }
    if (parentId === selectedBrandId.value) {
      return
    }
    if (brandPickedByUser.value) {
      filters.businessNodeId = ''
    } else {
      selectedBrandId.value = parentId
    }
  },
)

/** 根节点：优先 `library_root`，退化到唯一一个 `parent_node_id === null`。 */
const rootNode = computed<BusinessNodeView | null>(() => {
  const typed = nodes.value.find(
    (node) => node.parent_node_id === null && node.node_type_code === 'library_root',
  )
  if (typed) {
    return typed
  }
  const roots = nodes.value.filter((node) => node.parent_node_id === null)
  return roots.length === 1 ? (roots[0] ?? null) : null
})

const rootNodeId = computed(() => rootNode.value?.node_id ?? null)

/** chip 分组：一个品牌 + 它下面的项目（品牌缺失时 `brand` 为 null，项目照常列出）。 */
interface ProjectGroup {
  brand: BusinessNodeView | null
  projects: BusinessNodeView[]
}

/** 「项目」= `node_type_code === 'project'` 的节点，**按当前选中的品牌过滤**后分组。 */
const projectGroups = computed<ProjectGroup[]>(() => {
  const brandFilter = selectedBrandId.value
  const groups = new Map<string, BusinessNodeView[]>()
  for (const node of nodes.value) {
    if (node.node_type_code !== 'project' || node.parent_node_id === null) {
      continue
    }
    // 品牌筛选生效时只留该品牌下的项目：否则切品牌项目列表纹丝不动（用户报障）
    if (brandFilter && node.parent_node_id !== brandFilter) {
      continue
    }
    const list = groups.get(node.parent_node_id)
    if (list) {
      list.push(node)
    } else {
      groups.set(node.parent_node_id, [node])
    }
  }
  return [...groups.entries()]
    .map(([brandId, list]) => ({
      brand: nodes.value.find((node) => node.node_id === brandId) ?? null,
      projects: list.sort(
        (a, b) => a.sort_order - b.sort_order || a.node_id.localeCompare(b.node_id),
      ),
    }))
    .sort(
      (a, b) =>
        (a.brand?.sort_order ?? Number.MAX_SAFE_INTEGER) -
        (b.brand?.sort_order ?? Number.MAX_SAFE_INTEGER),
    )
})

/**
 * 全部项目节点（顺序 = 分组顺序）。
 *
 * **不能按「根的直接子节点」判定项目**：真实层级是 库根(`library_root`)
 * → 品牌(`brand`) → 项目(`project`)，根的直接子节点是**品牌节点**。
 * 按根的子节点判定会让 chip 显示品牌名、上传落点落在品牌节点上，
 * 于是品牌页项目行的「N 素材」永远不涨——用户看到的「数量不对」。
 */
const projects = computed<BusinessNodeView[]>(() =>
  projectGroups.value.flatMap((group) => group.projects),
)

/** 项目展示名由 `features/brand-context/labels` 提供（顶栏与页面同一份兜底）。 */

/** 分组头显示的品牌名：没有 `display_name` 时给一个明确可读的占位，不露 `nod_xxx`。 */
function brandGroupLabel(group: ProjectGroup): string {
  const name = group.brand?.display_name?.trim()
  return name && name !== '' ? name : '未命名品牌'
}

const treeRevision = computed(() => nodes.value[0]?.tree_revision ?? null)

// ---------------------------------------------------------------------------
// 多级标签（`AS-06` / `AS-07` 分类树）
//
// DDL 里这张表就叫「素材分类与标签树」（`db/ddl-DB-02.sql:111`），
// `asset_asset.project_tags` 的注释是「项目标签分类ID列表」——所以
// 「多级标签」就是分类树，不是另一套表，也不需要新造数据模型。
//
// 原实现：`/assets` 的「多级标签」是个 `<RouterLink to="/brands">`，而
// `/brands` 没有标签管理 → 点进去是死路（台账 `UE-tag-01`）。现在就地开面板：
// 树 + 「+ 一级标签」+ 每节点「＋子级」「删除」。
//
// ## 为什么逐层取，而不是一次 `GET /categories` 拿全
//
// `AS-06` 的列表**省略 `parent_id` 就是根层**，一次调用只返回一层。要画整棵树
// 必须按 `parent_id` 逐层翻（含每层自己的游标翻页）。前端不拼
// `?depth=99` 这种不存在的参数——那要么 422，要么静默只给根层，后者更难发现。
// ---------------------------------------------------------------------------

/** 整棵树的总节点上限：超过就报错停手，不静默截断（少几个标签更难发现）。 */
const CATEGORY_TREE_MAX_NODES = 2000
/** 分类树最大层数（防止脏数据构成环时无限展开）。 */
const CATEGORY_TREE_MAX_DEPTH = 12

async function fetchCategoryTree(signal?: AbortSignal): Promise<CategoryView[]> {
  const out: CategoryView[] = []
  const seen = new Set<string>()
  const queue: (string | null)[] = [null]
  let depth = 0
  while (queue.length > 0 && depth <= CATEGORY_TREE_MAX_DEPTH) {
    const level = queue.splice(0, queue.length)
    for (const parent of level) {
      let cursor: string | null = null
      for (let page = 0; page < CATEGORY_MAX_PAGES; page += 1) {
        const result: Page<CategoryView> = await api.get<Page<CategoryView>>(
          '/api/v1/asset/categories',
          {
            query: {
              library_id: session.libraryId,
              parent_id: parent ?? undefined,
              cursor,
              limit: CATEGORY_PAGE_LIMIT,
            },
            signal,
          },
        )
        for (const item of result.items) {
          // 只收「本层」节点：替身或脏数据把上层节点塞回来时不重复、也不会无限展开
          if (item.parent_id !== parent || seen.has(item.category_id)) {
            continue
          }
          seen.add(item.category_id)
          out.push(item)
          queue.push(item.category_id)
          if (out.length > CATEGORY_TREE_MAX_NODES) {
            throw new Error(
              `标签树超过 ${CATEGORY_TREE_MAX_NODES} 个节点，已中止（避免静默少数据）`,
            )
          }
        }
        cursor = result.next_cursor
        if (cursor === null) {
          break
        }
      }
    }
    depth += 1
  }
  return out
}

const showTagManager = ref(false)

const tagTreeQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'category-tree', session.libraryId),
  ),
  queryFn: ({ signal }) => fetchCategoryTree(signal),
  enabled: computed(() => scopeReady.value && showTagManager.value),
})

const tagNodes = computed<CategoryView[]>(() => tagTreeQuery.data.value ?? [])

const tagTreeError = computed(() => {
  const value = tagTreeQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

const tagRows = computed<{ node: CategoryView; depth: number }[]>(() => {
  const byParent = new Map<string, CategoryView[]>()
  for (const node of tagNodes.value) {
    const key = node.parent_id ?? ''
    const list = byParent.get(key) ?? []
    list.push(node)
    byParent.set(key, list)
  }
  const rows: { node: CategoryView; depth: number }[] = []
  const walk = (parent: string, depth: number): void => {
    if (depth > CATEGORY_TREE_MAX_DEPTH) {
      return
    }
    const children = (byParent.get(parent) ?? []).slice().sort(
      (a, b) =>
        a.sort_order - b.sort_order ||
        a.name.localeCompare(b.name, 'zh-Hans-CN') ||
        a.category_id.localeCompare(b.category_id),
    )
    for (const node of children) {
      rows.push({ node, depth })
      walk(node.category_id, depth + 1)
    }
  }
  walk('', 0)
  return rows
})

/** 新分类挂在哪个业务节点上（分类的复合外键要求它属于同一个节点）。 */
const tagNodeId = ref('')

/** 可选的挂载节点：有子项目就用子项目，没有就退回库根节点。 */
const tagNodeOptions = computed<BusinessNodeView[]>(() => {
  if (projects.value.length > 0) {
    return projects.value
  }
  return rootNode.value ? [rootNode.value] : []
})

/**
 * 多级标签面板的「当前范围」标题。
 *
 * 原型 `SparkRise(2).html:1212` 的写法是「{品牌名} / {项目名} · 支持任意层级…」。
 * 没用选中值时用「当前品牌 / 全部项目」兜底：界面不出现 `undefined`，
 * 也不暴露 `nod_xxx` 内部标识。
 *
 * （口径提醒：标签树在后端就是分类树——DDL 原文「素材分类与标签树」，素材的
 * 「项目标签」存的是这些节点的 `category_id`。这些话是给维护者看的，
 * 不放在用户界面上。）
 */
const tagScopeLabel = computed(() => {
  const brandIndex = brands.value.findIndex((brand) => brand.brand_id === selectedBrandId.value)
  const brand = brands.value[brandIndex]
  const brandName = brand ? brandLabel(brand, brandIndex) : '当前品牌'
  const project = nodes.value.find((node) => node.node_id === filters.businessNodeId)
  const projectName = project?.display_name?.trim() || '全部项目'
  return `${brandName} / ${projectName}`
})

function startAddChild(node: CategoryView): void {
  addChildUnder.value = node.category_id
  newChildName.value = ''
  tagError.value = null
  tagNotice.value = null
}

function cancelAddChild(): void {
  addChildUnder.value = null
  newChildName.value = ''
}

function openTagManager(): void {
  tagNodeId.value =
    filters.businessNodeId || projects.value[0]?.node_id || rootNodeId.value || ''
  tagError.value = null
  tagNotice.value = null
  addChildUnder.value = null
  newRootName.value = ''
  showTagManager.value = true
}

const tagBusy = ref(false)
const tagNotice = ref<string | null>(null)
const tagError = ref<{ message: string; code: string } | null>(null)
const newRootName = ref('')
const newChildName = ref('')
/** 正在给哪个节点加子级（`null` = 没开输入框）。 */
const addChildUnder = ref<string | null>(null)
/** 待确认删除的节点（删除是物理删，必须先问一次）。 */
const deleteTagTarget = ref<CategoryView | null>(null)

/** 写操作为什么不能点（能力 / CSRF）。 */
const tagWriteBlockedReason = computed(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力，不能新增或删除标签'
  }
  if (session.writeCredentialsMissing) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  return undefined
})

/** 新建**一级**标签额外要求「有可挂载的业务节点」（子级跟父级走，不受这条限制）。 */
const tagRootBlockedReason = computed(() => {
  if (tagWriteBlockedReason.value) {
    return tagWriteBlockedReason.value
  }
  if (!tagNodeId.value) {
    return '这个素材库没有可用的业务节点，新一级标签无处可挂；请先在业务树里初始化库'
  }
  return undefined
})

function captureTagError(error: unknown, fallback: string): void {
  if (error instanceof ApiError) {
    tagError.value = { message: error.message, code: error.code }
  } else {
    tagError.value = { message: fallback, code: '' }
  }
}

async function createTagNode(parent: CategoryView | null, rawName: string): Promise<boolean> {
  const blocked = parent ? tagWriteBlockedReason.value : tagRootBlockedReason.value
  if (blocked) {
    tagError.value = { message: blocked, code: '' }
    return false
  }
  const name = rawName.trim()
  if (!name) {
    tagError.value = { message: '标签名不能为空', code: '' }
    return false
  }
  tagBusy.value = true
  tagError.value = null
  tagNotice.value = null
  const commandId = newIdempotencyKey()
  try {
    // 子级必须与父级同节点（DDL 的 (tenant, library, business_node_id) 复合外键），
    // 所以取父级的节点，而不是面板顶部选的那个。
    const businessNodeId = parent ? parent.business_node_id : tagNodeId.value
    const created = await api.post<CategoryView>(
      '/api/v1/asset/categories',
      {
        business_node_id: businessNodeId,
        name,
        parent_id: parent ? parent.category_id : null,
        sort_order: 0,
        command_id: commandId,
      },
      { query: { library_id: session.libraryId }, idempotencyKey: commandId },
    )
    tagNotice.value = parent
      ? `已在「${parent.name}」下新增子级标签「${created.name}」`
      : `已新增一级标签「${created.name}」`
    addChildUnder.value = null
    newChildName.value = ''
    newRootName.value = ''
    void tagTreeQuery.refetch()
    // 详情面板的分类名来自 `categoriesQuery`，新增后它也要知道
    void categoriesQuery.refetch()
    return true
  } catch (error) {
    captureTagError(error, '新增标签未完成，请稍后重试')
    return false
  } finally {
    tagBusy.value = false
  }
}

async function confirmDeleteTag(): Promise<void> {
  const node = deleteTagTarget.value
  if (!node || tagBusy.value) {
    return
  }
  tagBusy.value = true
  tagError.value = null
  tagNotice.value = null
  try {
    await api.delete<CategoryDeletedView>(
      `/api/v1/asset/categories/${encodeURIComponent(node.category_id)}`,
      {
        // force=true 的语义是「子级上移一级 + 素材摘除该分类引用后再删」，
        // 不是「连子级一起删」——见下方确认文案。
        query: { library_id: session.libraryId, force: true },
        headers: { 'If-Match': String(node.revision) },
        idempotencyKey: true,
      },
    )
    tagNotice.value = `已删除标签「${node.name}」${node.depth > 0 ? '（子级已上移一级）' : ''}`
    deleteTagTarget.value = null
    void tagTreeQuery.refetch()
    void categoriesQuery.refetch()
    void listQuery.refetch()
    void catalogQuery.refetch()
    if (selectedId.value) {
      void detailQuery.refetch()
    }
  } catch (error) {
    deleteTagTarget.value = null
    captureTagError(error, '删除标签未完成，请稍后重试')
  } finally {
    tagBusy.value = false
  }
}


// ---------------------------------------------------------------------------
// 数字人（`AS-19 GET /avatars`，真实档案）
// ---------------------------------------------------------------------------

const avatarsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'avatars', session.libraryId)),
  queryFn: ({ signal }) =>
    api.get<Page<AvatarView>>('/api/v1/asset/avatars', {
      query: { library_id: session.libraryId, limit: 50 },
      signal,
    }),
  enabled: computed(() => scopeReady.value && canManage.value),
})

const avatars = computed<AvatarView[]>(() => avatarsQuery.data.value?.items ?? [])
const expandedAvatarId = ref<string | null>(null)

function avatarParam(avatar: AvatarView, key: string): string {
  const value = avatar.params?.[key]
  return typeof value === 'string' && value !== '' ? value : '未配置'
}

/**
 * 新建数字人（原型 `renderDigitalModalHTML`，`SparkRise(2).html:1747-1764`）。
 *
 * 字段取原型的四项（名称 / 头像简称 / 音色 / 语速 / 口播模板），其中音色与语速
 * 写进 `params.voice` / `params.speed`——列表读的就是这两个键，自造键名会让刚
 * 建好的数字人显示「未配置」。
 *
 * `auth_expire`（肖像授权到期时间）是原型没有、但 `AS-19` **必填**的字段
 * （`26`：不允许「永久授权」的头像记录），所以表单里必须收一个到期时间，
 * 否则请求注定 422；时间本地值 → 带时区 ISO 复用 `avatarRules.toIsoWithTimezone`
 * （与 `/avatars` 页同一套换算与文案，不另写一份）。
 */
const AVATAR_VOICES = ['自然女声', '沉稳男声', '活力少女', '知性御姐'] as const
const AVATAR_SPEEDS = ['0.8x', '0.9x', '1.0x', '1.1x', '1.2x'] as const

const showAvatarDialog = ref(false)
const avatarSaving = ref(false)
const avatarError = ref<{ message: string; code: string } | null>(null)
/**
 * 正在配置的数字人（`null` = 新建）。原型 `renderDigitalModalHTML(aid)` 就是
 * 「新建 / 配置」共用一个弹窗（`SparkRise(2).html:1747-1764`）。
 */
const avatarEditingId = ref<string | null>(null)
const avatarEditingName = ref('')
const avatarEditingRevision = ref<Revision | null>(null)
/** 原 `params`：配置时只覆盖表单里的四个键，本页不认识的键原样带回（不丢已有参数）。 */
const avatarEditingParams = ref<Record<string, unknown>>({})
const avatarForm = reactive({
  name: '',
  shortName: '',
  voice: AVATAR_VOICES[0] as string,
  speed: '1.0x',
  template: '品牌种草 / 产品测评',
  authExpireLocal: '',
})

/** 新建数字人挂到哪个节点：与上传落点同一套规则（必须是 project 节点）。 */
const avatarTargetNodeId = computed<string | null>(() => uploadTargetNodeId.value)

/** 弹窗标题：新建 / 配置（配置时带当前名字，原型同款）。 */
const avatarDialogTitle = computed(() =>
  avatarEditingId.value ? `配置数字人 · ${avatarEditingName.value}` : '新建品牌数字人',
)

/** 旧档案里的音色 / 语速可能不在默认选项里：保留原值并补进下拉，不悄悄换成别的。 */
function withCurrentOption(options: readonly string[], current: string): string[] {
  return current !== '' && !options.includes(current) ? [current, ...options] : [...options]
}

const avatarVoiceOptions = computed(() => withCurrentOption(AVATAR_VOICES, avatarForm.voice))
const avatarSpeedOptions = computed(() => withCurrentOption(AVATAR_SPEEDS, avatarForm.speed))

/** 配置按钮为什么不能点（配置不需要再选节点：档案本身已经挂在节点上）。 */
const avatarEditBlockedReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力，不能修改数字人'
  }
  if (session.writeCredentialsMissing) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  return undefined
})

const avatarBlockedReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力，不能新建数字人'
  }
  if (session.writeCredentialsMissing) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  if (!hasLibrary.value) {
    return '请先选择素材库'
  }
  if (!avatarTargetNodeId.value) {
    return '数字人挂在当前项目下：请先在「项目」里选定一个项目（库里只有一个项目时自动选中）'
  }
  return undefined
})

function resetAvatarForm(): void {
  avatarForm.name = ''
  avatarForm.shortName = ''
  avatarForm.voice = AVATAR_VOICES[0]
  avatarForm.speed = '1.0x'
  avatarForm.template = '品牌种草 / 产品测评'
  avatarForm.authExpireLocal = ''
  avatarError.value = null
}

function openAvatarDialog(): void {
  if (avatarBlockedReason.value) {
    return
  }
  avatarEditingId.value = null
  avatarEditingName.value = ''
  avatarEditingRevision.value = null
  avatarEditingParams.value = {}
  resetAvatarForm()
  showAvatarDialog.value = true
}

/** 卡片「配置」：把档案当前值预填进同一个弹窗，保存走 `PATCH /avatars`。 */
function openAvatarEditDialog(avatar: AvatarView): void {
  if (avatarEditBlockedReason.value) {
    return
  }
  const params = avatar.params ?? {}
  const text = (key: string): string =>
    typeof params[key] === 'string' && params[key] !== '' ? (params[key] as string) : ''
  avatarEditingId.value = avatar.avatar_id
  avatarEditingName.value = avatar.avatar_name
  avatarEditingRevision.value = avatar.revision
  avatarEditingParams.value = { ...params }
  resetAvatarForm()
  avatarForm.name = avatar.avatar_name
  avatarForm.shortName = text('avatar_short')
  avatarForm.voice = text('voice') || AVATAR_VOICES[0]
  avatarForm.speed = text('speed') || '1.0x'
  avatarForm.template = text('template') || '品牌种草 / 产品测评'
  avatarForm.authExpireLocal = toLocalDateTimeValue(avatar.auth_expire)
  showAvatarDialog.value = true
}

async function submitAvatar(): Promise<void> {
  if (avatarSaving.value) {
    return
  }
  const name = avatarForm.name.trim()
  if (!name) {
    avatarError.value = { message: '请填写数字人名称', code: '' }
    return
  }
  const authExpire = toIsoWithTimezone(avatarForm.authExpireLocal)
  if (!authExpire) {
    avatarError.value = { message: '必须填写肖像授权到期时间（不允许永久授权）', code: '' }
    return
  }
  if (new Date(authExpire).getTime() <= Date.now()) {
    avatarError.value = { message: '授权到期时间必须晚于当前时间', code: '' }
    return
  }
  const editingId = avatarEditingId.value
  const nodeId = avatarTargetNodeId.value
  if (!editingId && !nodeId) {
    return
  }
  // 合并原 params 再覆盖表单里的四个键：档案里可能还有本页不认识的参数，
  // 整体替换等于把别人配好的东西删了
  const params: Record<string, unknown> = {
    ...avatarEditingParams.value,
    avatar_short: avatarForm.shortName.trim() || name.slice(0, 1),
    voice: avatarForm.voice,
    speed: avatarForm.speed,
    template: avatarForm.template.trim(),
  }
  avatarSaving.value = true
  avatarError.value = null
  const commandId = newIdempotencyKey()
  try {
    if (editingId) {
      await api.patch<AvatarView>(
        '/api/v1/asset/avatars',
        {
          avatar_id: editingId,
          avatar_name: name,
          params,
          auth_expire: authExpire,
        },
        {
          // CAS：后端按当前 revision 比对，别人刚改过会 409，不能拿旧快照覆盖
          headers: { 'If-Match': String(avatarEditingRevision.value ?? '') },
          idempotencyKey: commandId,
        },
      )
      showAvatarDialog.value = false
      deleteNotice.value = `已更新数字人「${name}」配置`
    } else {
      await api.post<AvatarView>(
        '/api/v1/asset/avatars',
        {
          business_node_id: nodeId ?? '',
          avatar_name: name,
          params,
          auth_expire: authExpire,
          params_schema_version: 'v1',
          rights_status: 'unknown',
          command_id: commandId,
        },
        { query: { library_id: session.libraryId }, idempotencyKey: commandId },
      )
      showAvatarDialog.value = false
      deleteNotice.value = `已新建数字人「${name}」`
    }
    void avatarsQuery.refetch()
  } catch (error) {
    avatarError.value =
      error instanceof ApiError
        ? { message: error.message, code: error.code }
        : { message: editingId ? '更新数字人未完成，请稍后重试' : '新建数字人未完成，请稍后重试', code: '' }
  } finally {
    avatarSaving.value = false
  }
}

// ---------------------------------------------------------------------------
// 回收站（`AS-14`）
// ---------------------------------------------------------------------------

/**
 * 一次取满一页（后端 `limit<=200`）。
 *
 * **计数不能等展开才拉**：按钮上的 `(n)` 原来读的是「展开后才发的查询」，
 * 没展开时恒为 `(0)`，而库里其实有素材——这是明确的错误信息（台账
 * `UE-verify-03`）。接口不给 `total`（`31` §1），所以只能取一页来数；
 * 一页装不下时如实显示 `200+`，不假装知道准确总数。
 */
const RECYCLE_PAGE_LIMIT = 200

const recycleQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'recycle', session.libraryId)),
  queryFn: ({ signal }) =>
    api.get<Page<AssetView>>('/api/v1/asset/recycle-bin', {
      query: { library_id: session.libraryId, limit: RECYCLE_PAGE_LIMIT },
      signal,
    }),
  enabled: computed(() => scopeReady.value && canManage.value),
})

const recycleItems = computed<AssetView[]>(() => recycleQuery.data.value?.items ?? [])

/** 还有下一页 → 计数只能说「至少这么多」。 */
const recycleTruncated = computed(() => (recycleQuery.data.value?.next_cursor ?? null) !== null)

const recycleCountLabel = computed(() =>
  recycleTruncated.value ? `${RECYCLE_PAGE_LIMIT}+` : String(recycleItems.value.length),
)

const recycleError = computed(() => {
  const value = recycleQuery.error.value
  return value instanceof ApiError && value.kind !== 'abort' ? value : null
})

/**
 * 清空回收站（`POST /api/v1/asset/recycle-bin/clear-requests`，原型 `emptyRecycle`，
 * `SparkRise(2).html:1967`）。
 *
 * 一次清空是不可逆动作：先就地展开确认区（不套第二层 `<dialog>`——原生弹窗嵌套
 * 会抢焦点，写法参考「删除标签确认」），确认后才发请求；结果如实显示，不静默成功。
 */
interface RecycleClearResult {
  status?: string
  processed?: number
  /** 后端只给 `reason: 'active_reference'`（活跃引用被跳过）；条数取数组长度，无 `skipped_count` */
  skipped?: { asset_id?: string; reason?: string }[]
  cleanup_objects?: number
  note?: string
}

const recycleClearConfirm = ref(false)
const recycleClearBusy = ref(false)
const recycleClearFailure = ref<{ message: string; code: string; traceId: string } | null>(null)

/** 清空为什么不能点（能力 / 写凭据 / 正忙）。 */
const recycleClearBlockedReason = computed<string | undefined>(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力，不能清空回收站'
  }
  if (session.writeCredentialsMissing) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  if (deleteBusy.value || recycleClearBusy.value) {
    return '正在处理，请稍候…'
  }
  return undefined
})

function openRecycle(): void {
  recycleClearConfirm.value = false
  recycleClearFailure.value = null
  showRecycle.value = true
}

function askClearRecycle(): void {
  if (recycleClearBlockedReason.value) {
    return
  }
  recycleClearFailure.value = null
  deleteNotice.value = null
  recycleClearConfirm.value = true
}

async function confirmClearRecycle(): Promise<void> {
  if (recycleClearBlockedReason.value) {
    return
  }
  recycleClearBusy.value = true
  recycleClearFailure.value = null
  const commandId = newIdempotencyKey()
  try {
    const result = await api.post<RecycleClearResult>(
      '/api/v1/asset/recycle-bin/clear-requests',
      { confirm: true, command_id: commandId },
      { query: { library_id: session.libraryId }, idempotencyKey: commandId },
    )
    const processed = typeof result?.processed === 'number' ? result.processed : 0
    const skipped = Array.isArray(result?.skipped) ? result.skipped : []
    const summary =
      skipped.length > 0
        ? `已清空 ${processed} 条回收站素材，${skipped.length} 条因仍被活跃引用被跳过`
        : `已清空 ${processed} 条回收站素材`
    deleteNotice.value = result?.note ? `${summary}。${result.note}` : summary
    recycleClearConfirm.value = false
    void recycleQuery.refetch()
    void listQuery.refetch()
    void catalogQuery.refetch()
    if (selectedId.value) {
      void detailQuery.refetch()
    }
  } catch (error) {
    recycleClearFailure.value =
      error instanceof ApiError
        ? { message: error.message, code: error.code, traceId: error.traceId }
        : { message: '清空回收站未完成，请稍后重试', code: '', traceId: '' }
  } finally {
    recycleClearBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 选中项与详情
// ---------------------------------------------------------------------------

const selectedId = ref<string | null>(null)
const inspectorDirty = ref(false)

const initialTab = computed<'detail' | 'brand'>(() =>
  route.query.tab === 'brand' ? 'brand' : 'detail',
)

const detailKey = computed(() =>
  scopedQueryKey(context.scopeKey, 'asset', 'detail', selectedId.value ?? 'none'),
)

const detailQuery = useQuery({
  queryKey: detailKey,
  queryFn: ({ signal }) =>
    api.get<AssetView>(`/api/v1/asset/assets/${selectedId.value}`, { signal }),
  enabled: computed(() => Boolean(selectedId.value) && session.authenticated),
})

const selectedAsset = computed<AssetView | null>(() => {
  if (!selectedId.value) {
    return null
  }
  return (
    detailQuery.data.value ??
    loadedAssets.value.find((asset) => asset.asset_id === selectedId.value) ??
    catalog.value.find((asset) => asset.asset_id === selectedId.value) ??
    null
  )
})

function setInspectorDirty(value: boolean): void {
  inspectorDirty.value = value
}

function selectAsset(assetId: string): void {
  if (assetId === selectedId.value) {
    return
  }
  if (inspectorDirty.value) {
    const ok = window.confirm('当前有未保存的修改，切换素材会丢弃这些修改。继续吗？')
    if (!ok) {
      return
    }
  }
  selectedId.value = assetId
}

function onAssetUpdated(updated: AssetView): void {
  queryClient.setQueryData(detailKey.value, updated)
  void listQuery.refetch()
  void catalogQuery.refetch()
}

function onBrandUpdated(updated: BrandView): void {
  // 服务端已回写档案：刷新列表让 chip 名称与 revision 一起更新（不做本地乐观拼装）
  void brandsQuery.refetch()
  selectedBrandId.value = updated.brand_id
}

/** 版本变化（替换素材 / 登记新版本）：详情与两个列表都可能改（size / version / sha）。 */
function onAssetChanged(): void {
  void detailQuery.refetch()
  void listQuery.refetch()
  void catalogQuery.refetch()
}

// ---------------------------------------------------------------------------
// 删除 / 彻底删除 / 恢复（`AS-13`）：列表与详情只发「请求」，二次确认在本页统一弹一次
//
// ## 三种 mode
//
// `soft` 进回收站；`purge` 标彻底删除（不可恢复）；`restore` 从回收站放回列表。
// 后两种只在回收站里发起——`purge` 作用在已软删的素材上，`restore` 同理。
// 恢复接口是后端 `UE-asset-04` 补的（原来只有 `soft|purge`，所以本页只能写
// 「暂不支持恢复」——那句话现在已删掉，因为接口有了）。
// ---------------------------------------------------------------------------

type DeleteMode = 'soft' | 'purge' | 'restore'

interface DeleteTarget {
  asset: AssetView
  mode: DeleteMode
}

interface DeleteFailure {
  /** 服务端 `message`（受审模板，原样展示） */
  message: string
  /**
   * 针对 `restore` 的可执行提示（「请选归属项目」「换个项目」）。
   * 服务端 message 可能只是「字段不符合要求」，用户看完仍不知道做什么。
   */
  hint: string | null
  /** `data.code`：正文给人话，原码放 `title` */
  code: string
  /** `data.reason` 精确原因（如 `HIER_ACTIVE_REFERENCE`） */
  reason: string | null
  traceId: string
}

const deleteTarget = ref<DeleteTarget | null>(null)
const deleteBusy = ref(false)
const deleteFailure = ref<DeleteFailure | null>(null)
const deleteNotice = ref<string | null>(null)

const deleteDialogTitle = computed(() => {
  const mode = deleteTarget.value?.mode
  if (mode === 'purge') {
    return '彻底删除素材'
  }
  return mode === 'restore' ? '从回收站恢复素材' : '移入回收站'
})

const deleteTargetName = computed(() =>
  deleteTarget.value ? assetName(deleteTarget.value.asset) : '',
)

/**
 * 恢复后归属的项目（只有 `restore` 用）。
 *
 * `AS-13` 的 restore 现在**必须**给 `business_node_id`（后端校验它是本库的
 * project 节点）：恢复要重建 `asset_asset` 的业务归属，后端猜不出来。
 */
const restoreNodeId = ref('')

/** 恢复不能点/不能发的三种情况；文案说清下一步，不写「无法恢复」这种空话。 */
const restoreNodeBlockedReason = computed(() => {
  if (deleteTarget.value?.mode !== 'restore') {
    return undefined
  }
  if (projects.value.length === 0) {
    return '当前库没有可恢复到的项目节点，请先在「管理品牌 / 项目」里创建项目'
  }
  if (!restoreNodeId.value) {
    return '请先选择恢复后归属的项目'
  }
  return undefined
})

function askDelete(asset: AssetView, mode: DeleteMode): void {
  deleteTarget.value = { asset, mode }
  deleteFailure.value = null
  deleteNotice.value = null
  // 默认值跟上传落点同一套规则：页面上选中的项目 → 库里唯一项目 → 都不给（不替用户猜）
  restoreNodeId.value = uploadTargetNodeId.value ?? ''
}

function cancelDelete(): void {
  if (deleteBusy.value) {
    return
  }
  deleteTarget.value = null
  deleteFailure.value = null
  restoreNodeId.value = ''
}

/**
 * restore 的两类可预期失败要直接说「下一步怎么办」，不让「字段不符合要求」当唯一提示：
 * - 没带 / 带了不可用的归属项目（400/422，服务端提到 `business_node_id` 或「归属项目」）；
 * - 目标项目下已有同 sha256 素材（409 `UNIQUE_CONFLICT`，素材迁移后很常见）。
 * 其它失败仍走服务端 message + `errorCodeLabel` 的既有口径，不新造一套文案体系。
 */
function restoreFailureHint(target: DeleteTarget, error: ApiError): string | null {
  if (target.mode !== 'restore') {
    return null
  }
  const text = `${error.message} ${error.developerMessage}`
  // 只认「同内容重复」这一种 409：别的 409（并发版本冲突等）不能这么说
  if (error.reason === 'UNIQUE_CONFLICT' || (error.httpStatus === 409 && text.includes('相同内容'))) {
    return '该项目下已存在相同内容的素材，请选择其它项目'
  }
  const mentionsNode =
    text.includes('归属项目') || error.fieldErrors.some((field) => field.path.includes('business_node_id'))
  return mentionsNode ? '请选择恢复后归属的项目' : null
}

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target || deleteBusy.value) {
    return
  }
  // 恢复没有归属项目就不发请求：后端必然 400，前端不该发出注定失败的请求
  if (target.mode === 'restore' && restoreNodeBlockedReason.value) {
    return
  }
  deleteBusy.value = true
  deleteFailure.value = null
  deleteNotice.value = null
  const commandId = newIdempotencyKey()
  try {
    const result = await api.post<AssetDeletedView>(
      `/api/v1/asset/assets/${encodeURIComponent(target.asset.asset_id)}/deletion-requests`,
      {
        mode: target.mode,
        // purge 必须显式确认；soft 不带，避免把「危险意图」写进普通删除
        confirm: target.mode === 'purge',
        expected_revision: target.asset.revision,
        command_id: commandId,
        // 只有 restore 需要归属项目：soft/purge 带上只是噪音
        ...(target.mode === 'restore' ? { business_node_id: restoreNodeId.value } : {}),
      },
      { idempotencyKey: commandId },
    )
    deleteTarget.value = null
    if (target.mode === 'purge') {
      deleteNotice.value = `已提交彻底删除：${result.note}`
    } else if (target.mode === 'restore') {
      deleteNotice.value = `已从回收站恢复「${assetName(target.asset)}」，素材列表已刷新`
    } else {
      deleteNotice.value = '已移入回收站，可在回收站恢复或彻底删除'
    }
    if (selectedId.value === target.asset.asset_id) {
      selectedId.value = null
    }
    void listQuery.refetch()
    void catalogQuery.refetch()
    // D-4：删除/恢复改变节点子树计数，nodesQuery 缓存里的 asset_count 必须同步刷新，
    // 否则统计卡「项目素材总数」停在旧值，与列表条数对不上。
    void nodesQuery.refetch()
    if (showRecycle.value) {
      void recycleQuery.refetch()
    }
  } catch (error) {
    if (error instanceof ApiError) {
      // 409（仍被活跃引用）不能被说成「通用失败」：服务端 message 说明原因，
      // 人话由 `errorCodeLabel` 给，原码留在 title 供排查（RO-err-01 口径）
      deleteFailure.value = {
        message: error.message,
        hint: restoreFailureHint(target, error),
        code: error.code,
        reason: error.reason ?? null,
        traceId: error.traceId,
      }
    } else {
      deleteFailure.value = {
        message: '删除未完成，请稍后重试',
        hint: null,
        code: '',
        reason: null,
        traceId: '',
      }
    }
  } finally {
    deleteBusy.value = false
  }
}

// ---------------------------------------------------------------------------
// 上传（`AS-08/09` 直传 + `AS-40` 登记主档）
// ---------------------------------------------------------------------------

const nodesError = computed(() => Boolean(nodesQuery.error.value))

/**
 * 上传落点 = 用户**当前选中的那个项目节点**。
 *
 * 两条硬约束：
 * 1. 只接受 `project` 节点。品牌节点/库根不是项目，上传到它们以后品牌页
 *    项目行的「N 素材」永远不会涨——那正是「添加素材后数量不对」的成因。
 * 2. 没有可用项目时不回退到任何上级节点：宁可禁用上传，也不静默挂到
 *    库根或品牌节点上（静默挂根正是这个 bug 的原形）。
 */
const uploadTargetNodeId = computed<string | null>(() => {
  const selected = filters.businessNodeId
  if (selected && projects.value.some((node) => node.node_id === selected)) {
    return selected
  }
  // 库里只有一个项目时没有歧义，替用户选中；有多个就必须让他自己选，不替他猜
  return projects.value.length === 1 ? (projects.value[0]?.node_id ?? null) : null
})

/** 上传落点的显示名（让用户在上传前就能看见素材会挂到哪个节点）。 */
const uploadTargetLabel = computed<string | null>(() => {
  const nodeId = uploadTargetNodeId.value
  if (!nodeId) {
    return null
  }
  const node = nodes.value.find((candidate) => candidate.node_id === nodeId)
  return node?.display_name?.trim() || '所选节点'
})

const uploadBlockedReason = computed(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力'
  }
  if (!hasLibrary.value) {
    return '请先选择素材库'
  }
  if (nodesQuery.isPending.value) {
    return '正在读取当前库的业务节点…'
  }
  if (nodesError.value) {
    return '读取当前库业务节点失败，暂时无法上传（素材需要挂在节点上）'
  }
  if (!rootNodeId.value) {
    return '当前库没有可用的根节点，无法登记素材；请先在业务树里确认库已初始化'
  }
  if (!uploadTargetNodeId.value) {
    if (projects.value.length > 0) {
      return '请先在上方的「项目」里选定一个项目，再上传素材：素材必须挂在具体项目节点上，本页不会把它挂到库根'
    }
    // 选了品牌但该品牌下没有项目：说清「是这个品牌还没有项目」，别让用户以为整库都坏了
    return selectedBrandId.value
      ? `「${selectedBrandLabel.value}」下还没有项目，素材没有可挂载的位置；请先在该品牌下新建项目，再回来上传`
      : '当前库还没有项目节点，素材没有可挂载的位置；请先到「管理品牌 / 项目」新建一个项目，再回来上传'
  }
  return undefined
})

const showUpload = ref(false)
/** 上传被拦下时的原因（页面可见，不能只当按钮 title 藏起来）。 */
const uploadNotice = ref<string | null>(null)
const uploadPanel = ref<{ openPicker: () => void } | null>(null)
const uploadQueue = useUploadQueue({
  api,
  resolveBusinessNodeId: () => uploadTargetNodeId.value,
  // 解析任务进入终态后刷新列表：素材状态以服务端为准，前端不自行改本地行
  onParseSettled: () => refreshAssetViews(),
})

/** 统一刷新素材相关查询（上传完成、解析终态、手动开始解析后都用它）。 */
function refreshAssetViews(): void {
  void listQuery.refetch()
  void catalogQuery.refetch()
  void nodesQuery.refetch()
  if (selectedId.value) {
    void detailQuery.refetch()
  }
}

function startUpload(): void {
  // 不可上传时把原因**说出来**：之前直接 return，用户只看到按钮「点了没反应”。
  if (uploadBlockedReason.value) {
    uploadNotice.value = uploadBlockedReason.value
    return
  }
  uploadNotice.value = null
  showUpload.value = true
  void nextTick(() => uploadPanel.value?.openPicker())
}

function onPick(files: File[]): void {
  uploadQueue.addFiles(files)
}

const dragActive = ref(false)

function onDrop(event: DragEvent): void {
  dragActive.value = false
  const files = event.dataTransfer?.files ? Array.from(event.dataTransfer.files) : []
  if (files.length === 0) {
    return
  }
  if (uploadBlockedReason.value) {
    return
  }
  showUpload.value = true
  uploadQueue.addFiles(files)
}

/** 上传结束刷新：按「已建出的素材 id 数量」触发（串行时前一行结束 ≠ 全部登记完）。 */
watch(
  () => uploadQueue.createdAssetIds.value.length,
  (count) => {
    if (count > 0) {
      // D-4：新登记素材会让节点子树 asset_count 变化，同步刷新统计卡来源。
      refreshAssetViews()
    }
  },
)

// ---------------------------------------------------------------------------
// 商品链接提取（后端无接口：只保留 UI + 说明，不伪造结果）
// ---------------------------------------------------------------------------

const extractLink = ref('')
const extractNotice = ref<string | null>(null)

const EXTRACT_PLACEHOLDER =
  '粘贴淘宝 / 京东 / 抖音小店商品链接，一键提取主图、360°展示与价格规格'

function fillSampleLink(): void {
  extractLink.value = 'https://item.taobao.com/item.htm?id=000000000000'
  extractNotice.value = null
}

function tryExtract(): void {
  extractNotice.value = '商品链接提取暂未开放，请先到素材库手动上传素材。'
}

// ---------------------------------------------------------------------------
// 解析重试：**重放 `AS-16`**（没有专用重试接口）
//
// ## 为什么「重试」等于「再发一次入库接单」
//
// AS-16 按不可变版本 ID 重试，版本缺失时不猜测。202 仅代表受理。
const RETRY_MECHANISM = '重新解析：按素材当前版本重新提交解析，等待多久以任务状态为准'

interface RetryOutcome {
  assetId: string
  name: string
  ok: boolean
  /** 受理后的业务任务号（`AI-03 GET /ai/tasks/{id}` 用它查进度） */
  taskId?: string
  message?: string
  code?: string
}

const retryBusy = ref(false)
const retryingAssetId = ref<string | null>(null)
const retryProgress = ref<{ done: number; total: number } | null>(null)
const retryOutcomes = ref<RetryOutcome[]>([])
const retryFailure = ref<{ message: string; code: string } | null>(null)

const failedAssets = computed(() => catalog.value.filter((asset) => asset.status === 'failed'))

const retryBlockedReason = computed(() => {
  if (!canManage.value) {
    return '当前角色没有素材管理能力，不能重试解析'
  }
  if (session.writeCredentialsMissing) {
    return '当前登录状态已过期，请重新登录后再试'
  }
  if (!hasLibrary.value) {
    return '请先选择素材库'
  }
  return undefined
})

const retrySummary = computed(() => {
  const list = retryOutcomes.value
  if (list.length === 0) {
    return null
  }
  const accepted = list.filter((item) => item.ok).length
  return `本轮重试 ${list.length} 条：受理 ${accepted} 条，未受理 ${list.length - accepted} 条`
})

/** 手动开始/重试解析后的后台轮询：终态后刷新列表（不阻塞重试按钮）。 */
const parseWatchers = new Set<string>()
async function watchParseTask(assetId: string, taskId: string): Promise<void> {
  if (parseWatchers.has(assetId)) {
    return
  }
  parseWatchers.add(assetId)
  try {
    for (let attempt = 0; attempt < 150; attempt += 1) {
      try {
        const view = await api.get<{ status: string }>(
          `/api/v1/ai/tasks/${encodeURIComponent(taskId)}`,
        )
        if (view.status === 'ready' || view.status === 'failed') {
          refreshAssetViews()
          return
        }
      } catch {
        // 单次查询失败不打断轮询：任务仍在跑，下一次再查；用户也可手动刷新
      }
      await new Promise((resolve) => setTimeout(resolve, 2000))
    }
  } finally {
    parseWatchers.delete(assetId)
  }
}

async function requestParseRetry(asset: AssetView): Promise<RetryOutcome> {
  const name = assetName(asset)
  const assetId = asset.asset_id
  try {
    const version = asset.current_version_id
    if (!version) {
      return {
        assetId,
        name,
        ok: false,
        message: '这条素材没有登记过版本（AS-12），没有可重放的输入，无法重试',
        code: '',
      }
    }
    const commandId = newIdempotencyKey()
    const accepted = await api.post<IngestAcceptedView>(
      '/api/v1/ai/assets/ingest',
      {
        asset_version_id: version,
      },
      { idempotencyKey: commandId },
    )
    void watchParseTask(assetId, accepted.task_id)
    return { assetId, name, ok: true, taskId: accepted.task_id }
  } catch (error) {
    if (error instanceof ApiError) {
      // 服务端 message 原样展示（受审模板），人话由 `errorCodeLabel` 给，
      // 原码进 `title`（RO-err-01 口径）
      return { assetId, name, ok: false, message: error.message, code: error.code }
    }
    return { assetId, name, ok: false, message: '重试请求没发出去，请稍后再试', code: '' }
  }
}

function finishRetryBatch(): void {
  retryBusy.value = false
  retryingAssetId.value = null
  retryProgress.value = null
  void listQuery.refetch()
  void catalogQuery.refetch()
  if (selectedId.value) {
    void detailQuery.refetch()
  }
}

async function retryOne(asset: AssetView): Promise<void> {
  const blocked = retryBlockedReason.value
  if (blocked) {
    retryFailure.value = { message: blocked, code: '' }
    return
  }
  if (retryBusy.value) {
    return
  }
  retryBusy.value = true
  retryingAssetId.value = asset.asset_id
  retryFailure.value = null
  retryOutcomes.value = []
  try {
    retryOutcomes.value = [await requestParseRetry(asset)]
  } finally {
    finishRetryBatch()
  }
}

async function retryAllFailed(): Promise<void> {
  const blocked = retryBlockedReason.value
  if (blocked) {
    retryFailure.value = { message: blocked, code: '' }
    return
  }
  if (retryBusy.value) {
    return
  }
  const targets = failedAssets.value
  if (targets.length === 0) {
    retryFailure.value = { message: '当前没有解析失败的素材，无需重试', code: '' }
    return
  }
  retryBusy.value = true
  retryFailure.value = null
  retryOutcomes.value = []
  let done = 0
  retryProgress.value = { done, total: targets.length }
  try {
    // 逐条串行：并发重放会把同一批素材同时塞满解析队列，
    // 用户也看不清「第几条失败了」。
    for (const asset of targets) {
      retryingAssetId.value = asset.asset_id
      const outcome = await requestParseRetry(asset)
      retryOutcomes.value = [...retryOutcomes.value, outcome]
      done += 1
      retryProgress.value = { done, total: targets.length }
    }
  } finally {
    finishRetryBatch()
  }
}

// ---------------------------------------------------------------------------
// 脏守卫：路由离开 + 关闭 / 刷新页面
// ---------------------------------------------------------------------------

onBeforeRouteLeave(() => {
  if (!inspectorDirty.value) {
    return true
  }
  return window.confirm('有未保存的素材 / 品牌修改，离开本页会丢弃这些修改。继续吗？')
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!inspectorDirty.value) {
    return
  }
  event.preventDefault()
}

onMounted(() => {
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
  if (searchTimer !== null) {
    clearTimeout(searchTimer)
  }
  uploadQueue.cancelAll()
})
</script>

<template>
  <div class="sr-assets">
    <!-- 页头（原型 pageHead `:1277-1279`） -->
    <header class="page-head">
      <div>
        <h1>品牌素材背景库</h1>
        <p class="sub">多品牌 · 多项目 · 多形态素材统一建库，AI 解析打标并建立 RAG 向量库</p>
      </div>
      <div class="row">
        <button type="button" class="btn-ghost" @click="openRecycle">
          回收站 ({{ recycleCountLabel }})
        </button>
        <button
          type="button"
          class="btn-primary"
          :disabled="Boolean(uploadBlockedReason)"
          :title="uploadBlockedReason"
          @click="startUpload"
        >
          批量上传素材
        </button>
      </div>
    </header>

    <p v-if="uploadNotice" class="sr-banner sr-banner--warning" role="alert" data-testid="upload-blocked-notice">
      {{ uploadNotice }}
    </p>

    <UploadPanel
      v-if="showUpload"
      ref="uploadPanel"
      :rows="uploadQueue.rows"
      :can-manage="canManage"
      :target-label="uploadTargetLabel"
      @pick="onPick"
      @retry="uploadQueue.retry"
      @remove="uploadQueue.remove"
      @clear-finished="uploadQueue.clearFinished"
    />

    <!-- 没有选定素材库：不是错误，是范围还没定。
         照原型把整页结构摆出来（各区块给空态），只在顶部给一条可操作的引导。 -->
    <p
      v-if="!hasLibrary"
      class="sr-banner sr-banner--warning"
      role="status"
      data-testid="assets-no-library-hint"
    >
      还没有选定素材库：请到素材库页把要用的库设为「当前库」，或
      <RouterLink class="link" to="/libraries">去素材库页新建一个</RouterLink>
      。选定后本页会自动加载该库的素材。
    </p>

    <p v-if="deleteNotice" class="notice">{{ deleteNotice }}</p>


      <!-- 区块 1：品牌 / 项目筛选条（原型 `:1344-1352`） -->
      <div class="brandbar">
        <div class="bb-sec">
          <label class="bb-label" for="brand-filter">品牌</label>
          <span v-if="!canBrand" class="small muted">无品牌档案能力</span>
          <template v-else>
            <!--
              品牌用下拉而不是平铺 chip：品牌数量会增长，chip 一多就把项目区挤走。
              下拉里**没有「全部品牌」**（用户明确不要），默认选中第一个品牌——
              右侧「品牌档案」因此始终有对象可显示。
              品牌名取业务节点 display_name（`asset_brand_profile` 没有 name 列）。
            -->
            <select
              id="brand-filter"
              v-model="selectedBrandId"
              class="brand-select"
              :disabled="brands.length === 0"
              @change="brandPickedByUser = true"
            >
              <option v-for="(brand, index) in brands" :key="brand.brand_id" :value="brand.brand_id">
                {{ brandLabel(brand, index) }}
              </option>
            </select>
            <span v-if="brandsQuery.error.value" class="small muted">{{ brandUnavailableReason }}</span>
            <span v-else-if="brands.length === 0" class="small muted">暂无品牌档案</span>
          </template>
        </div>
        <span class="bb-div" aria-hidden="true"></span>
        <div class="bb-sec">
          <span class="bb-label">项目</span>
          <div class="chips">
            <button
              type="button"
              class="chip-btn"
              :class="{ active: filters.businessNodeId === '' }"
              @click="filters.businessNodeId = ''"
            >
              全部项目
            </button>
            <!--
              原型（`SparkRise(2).html:1347`）项目区就是 `activeBrand().projects.map(chip)`：
              **不插任何品牌分组头**——品牌已由上面的下拉表达，这里再写一遍品牌名
              既重复又像漏洞（用户指截图报过）。
            -->
            <template v-for="group in projectGroups" :key="group.brand?.node_id ?? 'no-brand'">
              <button
                v-for="(node, index) in group.projects"
                :key="node.node_id"
                type="button"
                class="chip-btn"
                :class="{ active: filters.businessNodeId === node.node_id }"
                @click="filters.businessNodeId = filters.businessNodeId === node.node_id ? '' : node.node_id"
              >
                {{ projectLabel(node, index) }}
              </button>
            </template>
            <span v-if="projects.length === 0" class="small muted">
              {{ selectedBrandId ? '该品牌下还没有项目，可去「管理品牌 / 项目」新建' : '业务树暂无项目节点（品牌下还没有项目，可去「管理品牌 / 项目」新建）' }}
            </span>
          </div>
        </div>
        <span class="spacer"></span>
        <!--
          「多级标签」原来是 `<RouterLink to="/brands">`，而 /brands 没有标签管理
          → 点进去是死路（台账 UE-tag-01）。现在就地开标签树面板。
        -->
        <button type="button" class="btn-ghost btn-sm" @click="openTagManager">
          多级标签
        </button>
        <RouterLink class="btn-ghost btn-sm" to="/brands">管理品牌 / 项目</RouterLink>
      </div>

      <!-- 区块 2：4 张统计卡（点它切状态筛选） -->
      <div class="asset-stats" role="group" aria-label="素材状态筛选">
        <button
          v-for="card in STAT_CARDS"
          :key="card.key"
          type="button"
          class="stat-card"
          :class="{ active: filters.status === card.key }"
          :aria-pressed="filters.status === card.key"
          @click="filters.status = card.key"
        >
          <span>
            <span class="sl">{{ card.label }}</span>
            <span class="sv">{{ statValue(card.key) }}</span>
          </span>
          <span class="sdot" :style="{ background: card.dot }"></span>
        </button>
      </div>

      <!--
        >200 条时 `catalog` 只是抽样（单页上界 200，见 scopedAssetCount），
        所以「已入 RAG / 解析中 / 失败」与类型细分必须标明取样范围，
        否则它们加起来会小于「共 N 个」，用户会当成新的数字矛盾（BUG-002 同族）。
        ≤200 条时整段不渲染：那时抽样就是全量，提示只是噪音。
      -->
      <p v-if="statsSampled" class="small muted stat-sample-note" data-testid="stat-sample-note">
        状态与类型细分基于最近 {{ CATALOG_LIMIT }} 条素材（本范围共 {{ scopedAssetCount }} 条），
        不是全量分布；「共 {{ scopedAssetCount }} 个」来自素材库的实时计数，不受取样影响。
      </p>

      <!-- 区块 3：商品链接提取条（后端无接口 → 不伪造成功） -->
      <div class="extract">
        <span class="bb-label">商品链接提取</span>
        <input v-model="extractLink" :placeholder="EXTRACT_PLACEHOLDER" />
        <button type="button" class="btn-ghost btn-sm" @click="fillSampleLink">填入示例</button>
        <button
          type="button"
          class="btn-primary btn-sm"
          title="商品链接提取暂未开放，请先手动上传素材"
          @click="tryExtract"
        >
          一键提取
        </button>
        <span v-if="extractNotice" class="chip y">{{ extractNotice }}</span>
      </div>

      <!-- 左右两栏（原型 `:1280-1312`） -->
      <div class="assets-workspace">
        <section class="panel">
          <div class="panel-head">
            <div>
              <h3>项目素材</h3>
              <div class="sub" data-testid="assets-scope-line">
                {{ scopeLine }} · 共 {{ stats.total }} 个，当前显示 {{ visibleAssets.length }} 个
              </div>
            </div>
            <span class="chip g">RAG 已连接 · {{ stats.ready }} 条索引</span>
          </div>

          <!-- 区块 4：asset-toolbar -->
          <div class="asset-toolbar">
            <div class="search-wrap">
              <span class="search-ico" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <circle cx="11" cy="11" r="7" />
                  <path d="m20 20-3.5-3.5" />
                </svg>
              </span>
              <input
                v-model="searchText"
                class="search-input"
                type="search"
                placeholder="搜索名称、AI 或手动标签"
                aria-label="搜索素材"
              />
              <button
                v-if="searchText"
                type="button"
                class="search-clear"
                aria-label="清空搜索"
                @click="searchText = ''"
              >
                ×
              </button>
            </div>

            <select v-model="filters.status" class="sel-h" aria-label="按解析状态筛选">
              <option v-for="option in STATUS_OPTIONS" :key="option.value" :value="option.value">
                {{ option.label }}
              </option>
            </select>

            <button
              type="button"
              class="btn-ghost"
              :class="{ active: visualSearch }"
              @click="visualSearch = !visualSearch"
            >
              以图搜图
            </button>

            <div class="view-toggle" role="group" aria-label="视图切换">
              <button
                type="button"
                :class="{ active: viewMode === 'grid' }"
                title="网格视图"
                aria-label="网格视图"
                @click="viewMode = 'grid'"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <rect x="3" y="3" width="7" height="7" rx="1" />
                  <rect x="14" y="3" width="7" height="7" rx="1" />
                  <rect x="3" y="14" width="7" height="7" rx="1" />
                  <rect x="14" y="14" width="7" height="7" rx="1" />
                </svg>
              </button>
              <button
                type="button"
                :class="{ active: viewMode === 'list' }"
                title="列表视图"
                aria-label="列表视图"
                @click="viewMode = 'list'"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" />
                </svg>
              </button>
            </div>
          </div>

          <div v-if="visualSearch" class="vsearch-bar">
            <b>以图搜图已开启</b>
            <span>以图搜图暂未开放：当前只保留开关，开启后不会改变搜索结果。</span>
            <span class="spacer"></span>
            <button type="button" class="btn-ghost btn-sm" @click="visualSearch = false">
              退出以图搜图
            </button>
          </div>

          <!-- 区块 5：7 个分类 tab（带计数，切它是带 asset_type 真重查） -->
          <div class="cat-strip" role="tablist" aria-label="素材类型">
            <button
              v-for="tab in CAT_TABS"
              :key="tab.key"
              type="button"
              role="tab"
              :aria-selected="filters.assetType === tab.value"
              class="cat"
              :class="{ active: filters.assetType === tab.value }"
              @click="filters.assetType = tab.value"
            >
              {{ tab.key }}<em>{{ catCount(tab.value) }}</em>
            </button>
          </div>

          <!-- tag-filter-bar：项目标签（来自已加载素材的 project_tags） -->
          <div v-if="projectTags.length" class="tag-filter-bar">
            <span class="bb-label">项目标签</span>
            <div class="tag-filter-scroll">
              <button
                type="button"
                class="chip-btn"
                :class="{ active: filters.tag === '' }"
                @click="filters.tag = ''"
              >
                不限
              </button>
              <button
                v-for="tag in projectTags"
                :key="tag"
                type="button"
                class="chip-btn"
                :class="{ active: filters.tag === tag }"
                @click="filters.tag = filters.tag === tag ? '' : tag"
              >
                {{ tag }}
              </button>
            </div>
          </div>

          <!-- 区块 6：asset-grid
               查询被 `enabled` 关掉时 vue-query 的 isPending 恒真 → 先看范围是否就绪 -->
          <States v-if="scopeReady && listQuery.isPending.value" kind="loading" />

          <States
            v-else-if="listError"
            kind="error"
            :title="listError.message"
            :trace-id="listError.traceId"
            retryable
            @retry="listQuery.refetch()"
          />

          <!-- 有筛选条件时的空态 -->
          <div v-else-if="isEmpty && filtersActive" class="empty-block">
            <b>没有命中素材</b>
            <span>尝试清空筛选条件或更换关键词。</span>
            <button type="button" class="btn-ghost btn-sm" @click="resetFilters">重置筛选</button>
          </div>

          <!-- 范围还没就绪（没选素材库）：列表区如实说这里没有可列的东西 -->
          <div v-else-if="!scopeReady" class="empty-block">
            <b>还没有可列出的素材</b>
            <span>选定素材库后，这里会列出该库的素材。</span>
          </div>

          <!-- 无条件时的空态 -->
          <div v-else-if="isEmpty" class="empty-block">
            <b>这个素材库里还没有素材</b>
            <span>点击下方上传区域或顶部按钮添加素材。</span>
            <button
              type="button"
              class="btn-primary btn-sm"
              :disabled="Boolean(uploadBlockedReason)"
              :title="uploadBlockedReason"
              @click="startUpload"
            >
              上传第一个素材
            </button>
          </div>

          <template v-else>
            <div class="asset-grid" :class="{ 'list-mode': viewMode === 'list' }">
              <AssetCard
                v-for="asset in visibleAssets"
                :key="asset.asset_id"
                :asset="asset"
                :selected="asset.asset_id === selectedId"
                :can-delete="canManage"
                @select="selectAsset"
                @request-delete="(item) => askDelete(item, 'soft')"
              />
            </div>

            <!-- next_cursor 为 null 时不渲染按钮：它是「还有没有下一页」的唯一真值 -->
            <div v-if="listQuery.hasNextPage.value" class="row grid-foot">
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="listQuery.isFetchingNextPage.value"
                @click="listQuery.fetchNextPage()"
              >
                加载更多
              </button>
            </div>
            <p v-else class="small muted grid-foot">
              已到本列表末尾（{{ visibleAssets.length }} 个）。
              <template v-if="searchApplied">搜索只在已加载的 {{ loadedAssets.length }} 个素材内生效。</template>
            </p>
          </template>

          <!-- 区块 7：dropzone -->
          <div
            class="dropzone"
            :class="{ dragover: dragActive }"
            role="button"
            tabindex="0"
            @click="startUpload"
            @keydown.enter.prevent="startUpload"
            @keydown.space.prevent="startUpload"
            @dragover.prevent="dragActive = true"
            @dragleave.prevent="dragActive = false"
            @drop.prevent="onDrop"
          >
            <b>拖拽文件到此处，或点击批量上传</b>
            <span>支持 jpg / png / webp / mp4 / mov / mp3 / wav，单文件 ≤ 100MB，上传后自动 AI 解析并入库</span>
            <span v-if="uploadBlockedReason" class="small muted">{{ uploadBlockedReason }}</span>
          </div>
        </section>

        <!-- 区块 8/9：右侧粘性面板（两个 tab） -->
        <aside class="inspector-sticky">
          <section class="panel">
            <AssetInspector
              :asset="selectedAsset"
              :categories="categories"
              :brand="selectedBrand"
              :brand-name="selectedBrandNode?.display_name ?? ''"
              :brand-unavailable-reason="brandUnavailableReason"
              :tree-revision="treeRevision"
              :initial-tab="initialTab"
              :all-project-tags="projectTagPool"
              :projects="selectedBrandProjects"
              @updated="onAssetUpdated"
              @brand-updated="onBrandUpdated"
              @dirty-change="setInspectorDirty"
              @request-reload="detailQuery.refetch()"
              @request-delete="(item) => askDelete(item, 'soft')"
              @changed="onAssetChanged"
            />
          </section>
        </aside>
      </div>

      <!-- 回收站（`AS-14`）：原型是弹窗不是内嵌区块（`renderRecycleModalHTML`，
           `SparkRise(2).html:1439-1446`），点页头「回收站 (n)」弹出 -->
      <Dialog
        v-if="showRecycle"
        :open="showRecycle"
        title="素材回收站（保留 30 天）"
        @update:open="(value: boolean) => { if (!value) showRecycle = false }"
      >
        <p class="small muted">误删素材可一键恢复至原项目，超过 30 天自动清理。</p>
        <p v-if="deleteNotice" class="notice" data-testid="recycle-notice">{{ deleteNotice }}</p>

        <States v-if="scopeReady && recycleQuery.isPending.value" kind="loading" />
        <States
          v-else-if="recycleError"
          kind="error"
          :title="recycleError.message"
          :description="`失败原因：${errorCodeLabel(recycleError.code)}`"
          :trace-id="recycleError.traceId"
          retryable
          @retry="recycleQuery.refetch()"
        />
        <div v-else-if="recycleItems.length === 0" class="empty-block">
          <b>回收站为空</b>
          <span>删除的素材会在这里暂存 30 天</span>
        </div>
        <p v-if="recycleTruncated" class="small muted">
          回收站超过 {{ RECYCLE_PAGE_LIMIT }} 项，这里只列了前 {{ RECYCLE_PAGE_LIMIT }} 项。
        </p>
        <ul v-if="recycleItems.length > 0" class="recycle-list">
          <li v-for="item in recycleItems" :key="item.asset_id">
            <span class="tname">{{ assetName(item) }}</span>
            <span class="tmeta">{{ typeLabel(item.asset_type) }} · {{ formatBytes(item.size_bytes) }}</span>
            <button
              type="button"
              class="link"
              :disabled="!canManage || deleteBusy"
              @click="askDelete(item, 'restore')"
            >
              恢复
            </button>
            <button
              type="button"
              class="link danger"
              :disabled="!canManage || deleteBusy"
              @click="askDelete(item, 'purge')"
            >
              彻底删除
            </button>
          </li>
        </ul>

        <!-- 清空回收站失败：服务端 message + 人话原因，原码放 title（同删除失败的既有口径） -->
        <p
          v-if="recycleClearFailure"
          class="field-error"
          data-testid="recycle-clear-failure"
        >
          {{ recycleClearFailure.message }}
          <template v-if="recycleClearFailure.code">（{{ errorCodeLabel(recycleClearFailure.code) }}）</template>
        </p>

        <!-- 二次确认就地展开（不再套一层 Dialog：原生 <dialog> 嵌套会抢焦点，写法同「删除标签确认」） -->
        <div v-if="recycleClearConfirm" class="tag-delete-confirm" data-testid="recycle-clear-confirm">
          <p class="small">
            清空回收站？回收站里 <strong>{{ recycleItems.length }} 条</strong>素材将被<strong>彻底删除，无法恢复</strong>；
            仍被活跃引用的素材会被跳过并在结果里说明。
          </p>
          <div class="row">
            <button
              type="button"
              class="btn-ghost btn-sm"
              :disabled="recycleClearBusy"
              @click="recycleClearConfirm = false"
            >
              取消
            </button>
            <button
              type="button"
              class="btn-primary btn-sm"
              :disabled="Boolean(recycleClearBlockedReason)"
              :title="recycleClearBlockedReason"
              @click="confirmClearRecycle"
            >
              {{ recycleClearBusy ? '正在清空…' : '确认清空回收站' }}
            </button>
          </div>
        </div>

        <template #footer>
          <button
            v-if="recycleItems.length > 0"
            type="button"
            class="btn-ghost btn-sm"
            style="color: var(--sr-color-danger)"
            :disabled="Boolean(recycleClearBlockedReason)"
            :title="recycleClearBlockedReason"
            data-testid="recycle-clear"
            @click="askClearRecycle"
          >
            清空回收站
          </button>
          <span v-if="recycleItems.length > 0" class="spacer" />
          <button type="button" class="btn-primary btn-sm" @click="showRecycle = false">关闭</button>
        </template>
      </Dialog>

      <!-- 区块 10：数字人管理（`AS-19` 头像档案） -->
      <section class="panel mt">
        <div class="panel-head">
          <div>
            <h3>数字人管理</h3>
            <div class="sub">当前项目数字人形象、音色与语速统一配置，口播生成自动调用</div>
          </div>
          <button
            type="button"
            class="btn-ghost btn-sm"
            data-testid="avatar-open-create"
            :disabled="Boolean(avatarBlockedReason)"
            :title="avatarBlockedReason"
            @click="openAvatarDialog"
          >
            + 新建数字人
          </button>
        </div>

        <States v-if="scopeReady && avatarsQuery.isPending.value" kind="loading" />
        <div v-else-if="avatars.length === 0" class="empty-block">
          <b>暂无数字人</b>
          <span>点击右上角「+ 新建数字人」配置专属口播形象。</span>
        </div>
        <div v-else class="structure">
          <div v-for="avatar in avatars" :key="avatar.avatar_id" class="struct-item digit-item">
            <span class="digit-avatar">{{ (avatar.avatar_name || '人').slice(0, 1) }}</span>
            <div class="digit-main">
              <b>{{ avatar.avatar_name }}</b>
              <p>{{ statusLabel(avatar.status) }} · 权利：{{ avatar.rights_status === 'cleared' ? '已清权' : '待确认' }}</p>
              <div class="small muted">
                音色：{{ avatarParam(avatar, 'voice') }} · 语速：{{ avatarParam(avatar, 'speed') }} ·
                {{ avatarParam(avatar, 'template') }}
              </div>
              <div v-if="expandedAvatarId === avatar.avatar_id" class="small muted">
                授权到期：{{ avatar.auth_expire ? new Date(avatar.auth_expire).toLocaleDateString() : '未登记' }}
                · 渠道：{{ avatar.channels.length ? avatar.channels.join('、') : '未登记' }}
              </div>
            </div>
            <div class="row digit-actions">
              <button
                type="button"
                class="link"
                @click="expandedAvatarId = expandedAvatarId === avatar.avatar_id ? null : avatar.avatar_id"
              >
                {{ expandedAvatarId === avatar.avatar_id ? '收起' : '详情' }}
              </button>
              <button
                type="button"
                class="btn-ghost btn-sm"
                :disabled="Boolean(avatarEditBlockedReason)"
                :title="avatarEditBlockedReason"
                :data-testid="`avatar-config-${avatar.avatar_id}`"
                @click="openAvatarEditDialog(avatar)"
              >
                配置
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 区块 11：解析任务列表（6 列） -->
      <section class="panel mt">
        <div class="panel-head">
          <div>
            <h3>解析任务列表</h3>
            <div class="sub">
              待解析 ({{ stats.pending }}) / 成功 ({{ stats.ready }}) / 失败 ({{ stats.failed }})
              上传登记后自动提交解析；解析成功后自动写入 RAG 向量库
            </div>
          </div>
          <button
            type="button"
            class="btn-ghost btn-sm"
            :disabled="stats.failed === 0 || retryBusy || Boolean(retryBlockedReason)"
            :title="
              retryBlockedReason ||
              (stats.failed === 0 ? '当前没有解析失败的素材，无需重试' : RETRY_MECHANISM)
            "
            @click="retryAllFailed"
          >
            {{ retryBusy && retryProgress ? `正在重试 ${retryProgress.done + 1}/${retryProgress.total}` : `重试全部失败 (${stats.failed})` }}
          </button>
        </div>

        <div class="parse-table-wrap">
          <table class="parse-table">
            <thead>
              <tr>
                <th>素材</th>
                <th>类型</th>
                <th>状态</th>
                <th>AI 标签 / 说明</th>
                <th>版本</th>
                <th class="right">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="catalog.length === 0">
                <td colspan="6" class="center small muted">
                  {{ filters.businessNodeId ? '当前项目暂无素材' : '当前素材库暂无素材' }}
                </td>
              </tr>
              <tr v-for="asset in catalog" :key="asset.asset_id">
                <td>
                  <span class="tname">{{ assetName(asset) }}</span>
                  <span class="tmeta">{{ formatBytes(asset.size_bytes) }}</span>
                </td>
                <td>{{ isAvatar(asset) ? '数字人' : is3d(asset) ? '3D展示' : typeLabel(asset.asset_type) }}</td>
                <td><span class="chip" :class="statusTone(asset.status)">{{ statusLabel(asset.status) }}</span></td>
                <td class="muted">
                  <span
                    v-if="asset.status === 'failed'"
                    class="fail-reason"
                  >
                    {{ asset.error_code ? errorCodeLabel(asset.error_code) : '解析异常，请重试或替换' }}
                  </span>
                  <span v-else>{{ tagText(asset) }}</span>
                </td>
                <td>v{{ asset.version }}</td>
                <td class="right">
                  <button
                    v-if="asset.status === 'failed' || asset.status === 'pending'"
                    type="button"
                    class="link"
                    :class="{ disabled: retryBusy || Boolean(retryBlockedReason) }"
                    :disabled="retryBusy || Boolean(retryBlockedReason)"
                    :data-testid="asset.status === 'failed' ? `asset-retry-${asset.asset_id}` : `asset-start-parse-${asset.asset_id}`"
                    :title="retryBlockedReason || (asset.status === 'pending' ? '按素材当前版本提交 AI 解析' : RETRY_MECHANISM)"
                    @click="retryOne(asset)"
                  >
                    {{ retryingAssetId === asset.asset_id ? (asset.status === 'failed' ? '重试中…' : '提交中…') : (asset.status === 'failed' ? '重试' : '开始解析') }}
                  </button>
                  <button type="button" class="link" @click="selectAsset(asset.asset_id)">查看</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <!-- 重试结果：逐条如实显示（受理 ≠ 解析完成，失败带原始码） -->
        <div v-if="retryBlockedReason" class="notice" data-testid="retry-disabled-reason">
          重试不可用：{{ retryBlockedReason }}
        </div>
        <p
          v-if="retryFailure"
          class="field-error"
          data-testid="retry-failure"
        >
          {{ retryFailure.message }}
        </p>
        <div v-if="retrySummary" class="notice" data-testid="retry-summary">
          {{ retrySummary }}
          <ul class="retry-outcomes">
            <li
              v-for="outcome in retryOutcomes"
              :key="outcome.assetId"
              :class="outcome.ok ? 'ok' : 'bad'"
            >
              <span class="name">{{ outcome.name }}</span>
              <template v-if="outcome.ok">已受理，解析任务 {{ outcome.taskId }}（已进入队列，结果以任务状态为准）</template>
              <template v-else>
                未受理：{{ outcome.message }}
                <span v-if="outcome.code" class="small muted">（{{ errorCodeLabel(outcome.code) }}）</span>
              </template>
            </li>
          </ul>
        </div>
      </section>

    <!-- 新建 / 配置数字人（`AS-19 POST` / `PATCH /avatars`）：字段照原型
         `renderDigitalModalHTML`（`SparkRise(2).html:1747-1764`），另补 `auth_expire`——
         原型没有、接口必填 -->
    <Dialog
      v-if="showAvatarDialog"
      :open="showAvatarDialog"
      :title="avatarDialogTitle"
      @update:open="(value: boolean) => { if (!value) showAvatarDialog = false }"
    >
      <p class="small muted">保存后将同步到当前项目素材库，口播生成时自动调用</p>

      <div class="form-grid">
        <div class="field">
          <label for="dg-name">数字人名称 <span class="req">*</span></label>
          <input id="dg-name" v-model="avatarForm.name" data-autofocus placeholder="数字人 · 新形象" />
        </div>
        <div class="field">
          <label for="dg-short">头像简称（1字）</label>
          <input id="dg-short" v-model="avatarForm.shortName" maxlength="2" placeholder="新" />
        </div>
        <div class="field">
          <label for="dg-voice">配音音色</label>
          <select id="dg-voice" v-model="avatarForm.voice">
            <option v-for="voice in avatarVoiceOptions" :key="voice" :value="voice">{{ voice }}</option>
          </select>
        </div>
        <div class="field">
          <label for="dg-speed">播报语速</label>
          <select id="dg-speed" v-model="avatarForm.speed">
            <option v-for="speed in avatarSpeedOptions" :key="speed" :value="speed">{{ speed }}</option>
          </select>
        </div>
      </div>

      <div class="field">
        <label for="dg-template">口播风格 / 模板</label>
        <input id="dg-template" v-model="avatarForm.template" />
      </div>

      <div class="field">
        <label for="dg-expire">肖像授权到期时间 <span class="req">*</span></label>
        <input id="dg-expire" v-model="avatarForm.authExpireLocal" type="datetime-local" />
        <p class="field-note">
          不支持「永久授权」：到期后该数字人不能继续用于口播，需续期。
        </p>
      </div>

      <p v-if="avatarError" class="field-error">
        {{ avatarError.message }}
      </p>

      <template #footer>
        <button type="button" class="btn-ghost btn-sm" :disabled="avatarSaving" @click="showAvatarDialog = false">
          取消
        </button>
        <button type="button" class="btn-primary btn-sm" :disabled="avatarSaving" @click="submitAvatar">
          {{ avatarSaving ? '保存中…' : '保存数字人' }}
        </button>
      </template>
    </Dialog>

    <!--
      多级标签（`AS-06`/`AS-07` 分类树）。
      原来这里是 `<RouterLink to="/brands">`，而 /brands 没有标签管理 —— 点进去是死路
      （台账 `UE-tag-01`）。现在就地开面板：树 + 一级标签 + 子级 + 删除。
    -->
    <Dialog
      :open="showTagManager"
      title="多级标签"
      :return-focus-to="null"
      @update:open="(value) => (value ? undefined : (showTagManager = false))"
    >
      <p class="small muted">{{ tagScopeLabel }} · 支持任意层级，标签可应用到素材打标</p>

      <div class="tag-node-picker">
        <span class="bb-label">新标签挂在</span>
        <button
          v-for="(node, index) in tagNodeOptions"
          :key="node.node_id"
          type="button"
          class="chip-btn"
          :class="{ active: tagNodeId === node.node_id }"
          @click="tagNodeId = node.node_id"
        >
          {{ projectLabel(node, index) }}
        </button>
        <span v-if="tagNodeOptions.length === 0" class="small muted">
          这个素材库没有可用的业务节点，新标签无处可挂
        </span>
      </div>

      <div v-if="scopeReady && tagTreeQuery.isPending.value" class="small muted">正在读取标签树…</div>
      <p
        v-else-if="tagTreeError"
        class="field-error"
        data-testid="tag-tree-error"
      >
        {{ tagTreeError.message }}（{{ errorCodeLabel(tagTreeError.code) }}）
      </p>
      <div v-else>
        <p v-if="tagRows.length === 0" class="small muted">
          这个库还没有任何标签。用下面的「＋ 一级标签」建第一个。
        </p>
        <ul v-else class="tag-tree" data-testid="tag-tree">
          <li
            v-for="row in tagRows"
            :key="row.node.category_id"
            class="tag-tree__row"
            :style="{ paddingLeft: `${row.depth * 16}px` }"
          >
            <span class="tag-tree__name">{{ row.node.name }}</span>
            <!--
              层级徽标用**本地递归的 `row.depth`（根=0）**，不是接口的
              `CategoryView.depth`（DDL `asset_category.depth` / 仓储 `depth = 1`
              起算，根就是 1）。两者差一，直接 `node.depth + 1` 会把一级标签
              显示成「2 级」。本地 depth 与下面 `paddingLeft: row.depth * 16`
              同源，缩进和徽标不可能再打架（台账 `UE-verify-04`）。
            -->
            <span class="chip">{{ row.depth + 1 }} 级</span>
            <span class="tag-tree__acts">
              <button
                type="button"
                class="link"
                :class="{ disabled: tagBusy || Boolean(tagWriteBlockedReason) }"
                :disabled="tagBusy || Boolean(tagWriteBlockedReason)"
                :title="tagWriteBlockedReason || '在这个标签下新建子级'"
                :data-testid="`tag-add-child-${row.node.category_id}`"
                @click="startAddChild(row.node)"
              >
                ＋子级
              </button>
              <button
                type="button"
                class="link"
                :class="{ disabled: tagBusy || Boolean(tagWriteBlockedReason) }"
                :disabled="tagBusy || Boolean(tagWriteBlockedReason)"
                :title="tagWriteBlockedReason || '删除这个标签'"
                :data-testid="`tag-del-${row.node.category_id}`"
                @click="deleteTagTarget = row.node"
              >
                删除
              </button>
            </span>
            <div v-if="addChildUnder === row.node.category_id" class="tag-tree__form">
              <input
                v-model="newChildName"
                :aria-label="`在「${row.node.name}」下新建子级标签`"
                :placeholder="`在「${row.node.name}」下新建子级标签`"
                data-testid="tag-child-input"
                @keyup.enter="createTagNode(row.node, newChildName)"
              />
              <button
                type="button"
                class="btn-primary btn-sm"
                :disabled="tagBusy"
                @click="createTagNode(row.node, newChildName)"
              >
                添加
              </button>
              <button type="button" class="btn-ghost btn-sm" @click="cancelAddChild">取消</button>
            </div>
          </li>
        </ul>
      </div>

      <div class="tag-tree__form">
        <input
          v-model="newRootName"
          aria-label="新一级标签名称"
          placeholder="新一级标签名称"
          data-testid="tag-root-input"
          @keyup.enter="createTagNode(null, newRootName)"
        />
        <button
          type="button"
          class="btn-primary btn-sm"
          :disabled="tagBusy || Boolean(tagRootBlockedReason)"
          :title="tagRootBlockedReason || '在当前选中的项目下新建一级标签'"
          data-testid="tag-add-root"
          @click="createTagNode(null, newRootName)"
        >
          ＋ 一级标签
        </button>
      </div>

      <p v-if="tagWriteBlockedReason" class="small muted" data-testid="tag-disabled-reason">
        {{ tagWriteBlockedReason }}
      </p>
      <p
        v-if="tagError"
        class="field-error"
        data-testid="tag-error"
      >
        {{ tagError.message }}
        <template v-if="tagError.code">（{{ errorCodeLabel(tagError.code) }}）</template>
      </p>
      <p v-if="tagNotice" class="notice" data-testid="tag-notice">{{ tagNotice }}</p>

      <!-- 删除确认就地展开（不再套一层 Dialog：原生 <dialog> 嵌套会抢焦点） -->
      <div v-if="deleteTagTarget" class="tag-delete-confirm" data-testid="tag-delete-confirm">
        <p class="small">
          删除标签「{{ deleteTagTarget.name }}」？
          <template v-if="deleteTagTarget.depth < CATEGORY_TREE_MAX_DEPTH">
            它的<strong>子级会上移一级</strong>（不会被一起删掉），素材上对它的分类引用会被摘除。
          </template>
          分类是物理删除，无法撤销。
        </p>
        <div class="row">
          <Button variant="ghost" :disabled="tagBusy" @click="deleteTagTarget = null">取消</Button>
          <Button variant="danger" :loading="tagBusy" @click="confirmDeleteTag">确认删除</Button>
        </div>
      </div>

      <template #footer>
        <Button variant="ghost" @click="showTagManager = false">关闭</Button>
      </template>
    </Dialog>

    <!-- 删除二次确认：列表卡 / 详情面板 / 回收站共用一个弹层（只有一处会问） -->
    <Dialog
      :open="Boolean(deleteTarget)"
      :title="deleteDialogTitle"
      :return-focus-to="null"
      @update:open="(value) => (value ? undefined : cancelDelete())"
    >
      <p v-if="deleteTarget" class="small">
        <template v-if="deleteTarget.mode === 'purge'">
          「{{ deleteTargetName }}」将被<strong>彻底删除，无法恢复</strong>。服务端会把素材标记为
          彻底删除，并把它的对象标记为待清理（status=deleting）；对象存储里的文件由运维清理任务
          按保留期执行物理删除。
        </template>
        <template v-else-if="deleteTarget.mode === 'restore'">
          「{{ deleteTargetName }}」将从回收站恢复到素材列表，状态重置为「可用」。
          同一项目下若已有内容相同的素材，服务端会拒绝并说明原因。
        </template>
        <template v-else>
          「{{ deleteTargetName }}」将移入回收站：主列表与统计不再包含它，之后可在回收站恢复或彻底删除。
        </template>
      </p>

      <!--
        恢复必须指定归属项目：后端 `AS-13` restore 要 `business_node_id` 并校验
        它属于本库的 project 节点。选项只列 project 节点（品牌/库根不是素材归属）。
      -->
      <div v-if="deleteTarget?.mode === 'restore'" class="field">
        <label for="restore-target-node">恢复后归属的项目 <span class="req">*</span></label>
        <select
          id="restore-target-node"
          v-model="restoreNodeId"
          class="sr-input"
          :disabled="deleteBusy"
          :aria-describedby="restoreNodeBlockedReason ? 'restore-target-hint' : undefined"
        >
          <option value="">请选择项目</option>
          <optgroup
            v-for="group in projectGroups"
            :key="group.brand?.node_id ?? 'no-brand'"
            :label="brandGroupLabel(group)"
          >
            <option
              v-for="(node, index) in group.projects"
              :key="node.node_id"
              :value="node.node_id"
            >
              {{ projectLabel(node, index) }}
            </option>
          </optgroup>
        </select>
        <p v-if="restoreNodeBlockedReason" id="restore-target-hint" class="small muted">
          {{ restoreNodeBlockedReason }}
        </p>
      </div>

      <p v-if="deleteFailure" class="field-error">
        <template v-if="deleteFailure.hint">
          <strong>{{ deleteFailure.hint }}</strong><br />
        </template>
        {{ deleteFailure.message }}
      </p>
      <p v-if="deleteFailure && deleteFailure.code" class="small muted">
        失败原因：{{ errorCodeLabel(deleteFailure.code) }}
      </p>

      <template #footer>
        <Button variant="ghost" :disabled="deleteBusy" @click="cancelDelete">取消</Button>
        <Button
          :variant="deleteTarget?.mode === 'restore' ? 'primary' : 'danger'"
          :loading="deleteBusy"
          :disabled="Boolean(restoreNodeBlockedReason)"
          :disabled-reason="restoreNodeBlockedReason"
          @click="confirmDelete"
        >
          {{ deleteTarget?.mode === 'purge' ? '确认彻底删除' : deleteTarget?.mode === 'restore' ? '确认恢复' : '确认移入回收站' }}
        </Button>
      </template>
    </Dialog>
  </div>
</template>
