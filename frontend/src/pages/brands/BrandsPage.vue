<script setup lang="ts">
/**
 * P-023 品牌项目管理页：**纵向品牌卡片流**，逐条对齐原型
 * `docs/materials/SparkRise(2).html:1134-1159`（`renderBrandList` / `renderBrands`）。
 *
 * ## 为什么是这个骨架
 *
 * 原型一屏看到的是：品牌卡（`.bm-brand`）→ 卡内项目行（`.bm-proj`）→
 * 「进入素材库 →」。早先这页做成了「左列表 + 右常驻档案表单」的两栏骨架，
 * 项目被塞在表单下面——功能都在，但用户一眼就看出「和原型完全不一样」。
 * 这一版把 8 个档案字段收进弹窗，卡片流回到主位。
 *
 * ## 三处与原型不同（都是被后端契约逼出来的，不是偷懒）
 *
 * 1. 原型的「使用 / 使用中」是全局品牌上下文；本项目计划 DTO 里**没有**
 *    `brand_id`，`context-selections` 也没有 brand 维度——做假切换就是审计要
 *    清除的那类空转。所以改成行内的「当前查看」视觉态（`.cur`），按钮文案
 *    「查看档案」，只影响本页。
 * 2. 原型的「删除品牌 / 删除项目」：品牌接既有 `AS-03` 退役流程；
 *    项目后端没有删节点接口（要删走 `AS-34/AS-35` 影响集），按钮禁用并写明原因。
 * 3. 项目行的「N 素材 · N 分类」由前端按 `business_node_id` 现算（见下面的计数段），
 *    分类数只数根层（后端契约决定，见 `categoryCountsQuery`），
 *    拿不到就显示「—」，**不编数字**。
 *
 * 本页的品牌名来自业务节点 `display_name`：`asset_brand_profile` 没有 name 列
 * （台账 `UE-verify-02`）。
 *
 * ## 没有素材库时：新建品牌不再要求「先建库」
 *
 * 用户口径：「点新建品牌应直接能新增品牌」。所以「+ 新建品牌」不再因为没有
 * 库而拦下：打开弹窗前先把范围备齐（见 `prepareScopeForNewBrand`），库留在
 * 保存时由 `libraryProvision.ts` 自动准备——已有唯一库就复用（注册时建的
 * 那个），一个都没有才建默认库。多个可用库时**不猜**，让用户去「素材库」页
 * 点选，因为挑错库等于把品牌建到别处。
 */
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError, UNKNOWN_ERROR_MESSAGE } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { BrandView, CategoryView, Page, Revision } from '@/shared/api/types'
import { errorCodeLabel } from '@/shared/lib/errorLabels'
import States from '@/shared/ui/States/States.vue'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import {
  getBusinessContext,
  listAllBusinessNodes,
} from '@/features/manage-business-tree'
import { probeAvailableWorkspaces } from '@/features/switch-scope/api'
import type { BusinessNodeView, HierarchyPreviewView, LibraryView, WorkspaceBrief } from '@/shared/api/types'
import {
  createBusinessNode,
  createHierarchyChange,
  createHierarchyChangePreview,
  getNodeProfile,
  listBrands,
  patchBusinessNode,
  patchNodeProfile,
  requestBrandRetirement,
  upsertBrand,
} from './api'
import {
  BrandLibraryError,
  listEnabledLibraries,
  resolveLibraryForNewBrand,
} from './libraryProvision'
import type { BrandLibrary } from './libraryProvision'
import {
  amountFromProfile,
  buildProductFields,
  hasProductInput,
  parsePriceAmount,
  viewsFromProfile,
} from '@/features/brand-context/productProfile'

const session = useSessionStore()
const context = useContextStore()
const router = useRouter()
const queryClient = useQueryClient()

const canManage = computed(() => session.hasCapability(CAPABILITY.BRAND_PROFILE))
const writeBlocked = computed(() => session.writeCredentialsMissing)
/** 自动准备素材库（建库 / 列库 / 建节点）要 `asset_manage`。 */
const canManageAssets = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
const libraryId = computed(() => session.libraryId)

const WRITE_BLOCKED_REASON = '写凭证缺失，请重新登录'

// ---------------------------------------------------------------------------
// 品牌列表：游标分页（Page{items, next_cursor}）
// ---------------------------------------------------------------------------

const brandsQuery = useInfiniteQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'brands', 'list')),
  queryFn: ({ pageParam }) => listBrands({ libraryId: libraryId.value, cursor: pageParam }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  /**
   * **必须等 `library_id` 到位再发**：后端 `resolve_library` 缺库直接 400，
   * 而登录后 `context-selections`（`AC-05`）回来之前 `session.libraryId` 是 null
   * （台账 `UE-verify-01`）。别退回去只判 `canManage`。
   */
  enabled: computed(() => canManage.value && Boolean(libraryId.value)),
})

const brands = computed(() => brandsQuery.data.value?.pages.flatMap((page) => page.items) ?? [])

/** 是否还有下一页：**只认 `next_cursor`**（后端不给 total / has_more）。 */
const nextCursor = computed(() => {
  const pages = brandsQuery.data.value?.pages ?? []
  return pages.length === 0 ? null : (pages[pages.length - 1]?.next_cursor ?? null)
})

const listError = computed(() => {
  const value = brandsQuery.error.value
  return value instanceof ApiError ? value : null
})

// ---------------------------------------------------------------------------
// 业务树：一次拉全库节点，前端按父节点分组出「品牌 → 项目」
// ---------------------------------------------------------------------------

/** `listAllBusinessNodes` 单页 200 + 兜底 10 页，超过就可能没列全。 */
const NODE_FETCH_CEILING = 2000

const brandNodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'brand-nodes')),
  queryFn: () => listAllBusinessNodes(libraryId.value),
  enabled: computed(() => canManage.value && Boolean(libraryId.value)),
})

const allNodes = computed<BusinessNodeView[]>(() => brandNodesQuery.data.value ?? [])

/** `node_id` → 节点显示名。`brand_id` 就是品牌语义节点的 `node_id`（types.ts:206）。 */
const nodeNames = computed<Map<string, string>>(() => {
  const map = new Map<string, string>()
  for (const node of allNodes.value) {
    const name = node.display_name?.trim()
    if (name) {
      map.set(node.node_id, name)
    }
  }
  return map
})

/** `parent_node_id` → 项目节点（已按 `sort_order` 稳定排序）。 */
const projectsByParent = computed<Map<string, BusinessNodeView[]>>(() => {
  const map = new Map<string, BusinessNodeView[]>()
  for (const node of allNodes.value) {
    if (node.node_type_code !== 'project' || node.parent_node_id === null) {
      continue
    }
    map.set(node.parent_node_id, [...(map.get(node.parent_node_id) ?? []), node])
  }
  for (const list of map.values()) {
    list.sort((a, b) => a.sort_order - b.sort_order || a.node_id.localeCompare(b.node_id))
  }
  return map
})

function projectsOf(brandId: string): BusinessNodeView[] {
  return projectsByParent.value.get(brandId) ?? []
}

/** 业务树超过兜底页数上限时如实说明，不假装「就这些」。 */
const nodesTruncated = computed(() => allNodes.value.length >= NODE_FETCH_CEILING)

/** 建节点要的库树版本（同一库所有节点共用同一个库级 `tree_revision`）。 */
const nodesTreeRevision = computed<Revision | null>(() => allNodes.value[0]?.tree_revision ?? null)

/** 库根节点：`parent_node_id IS NULL` 的节点每库只允许一个（生成列唯一键）。 */
const libraryRoot = computed<BusinessNodeView | null>(
  () => allNodes.value.find((node) => node.parent_node_id === null) ?? null,
)

// ---------------------------------------------------------------------------
// 项目行的「N 素材 · N 分类」
//
// 素材数直接读节点的 `asset_count`（后端 `AS-32/33` 返回，语义 = 该节点**子树内**
// 未删除素材数，与 `GET /assets?business_node_id=<同节点>` 的条数一致）。
// 早先前端自己拉 200 条素材按 `business_node_id` 精确等值分组：既和后端的
// 子树口径打架（品牌节点自己不挂素材就恒 0），第 201 条起还会系统性偏小。
//
// 分类数仍由前端现算：后端没有分类子树计数，只能取根层（见下）。
// ---------------------------------------------------------------------------

/** 分类计数单页上限 200（后端 `le=200`）；分页没翻完就是下界。 */
const COUNT_PAGE_LIMIT = 200

const categoryCountsQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'categories', 'count-by-node', libraryId.value),
  ),
  /**
   * **不传 `parent_id` = 只列根层**（后端 `asset/api/routes/categories.py`：
   * 省略 `parent_id` 时只返回 `parent_id IS NULL` 那一层）。所以这个数字是
   * **根层分类数**，不是全层级分类数——子层要按 `parent_id` 逐层再请求，
   * 那是 N+1 轮请求，本页只为显示一个计数，不做。
   */
  queryFn: ({ signal }) =>
    api.get<Page<CategoryView>>('/api/v1/asset/categories', {
      query: { library_id: libraryId.value, limit: COUNT_PAGE_LIMIT },
      signal,
    }),
  enabled: computed(
    () => canManage.value && Boolean(libraryId.value) && brands.value.length > 0,
  ),
})

/**
 * 按 `business_node_id` 分组计数。
 *
 * 分类：后端只返回根层，所以这里数出来的是「该节点下直接挂的根层分类数」，
 * 界面文案也必须叫「分类」而不是「标签」——说「标签」会让人以为含所有层级。
 */
function groupByNode<T extends { business_node_id?: string }>(items: readonly T[]): Map<string, number> {
  const map = new Map<string, number>()
  for (const item of items) {
    const nodeId = item.business_node_id
    if (typeof nodeId !== 'string' || nodeId === '') {
      continue
    }
    map.set(nodeId, (map.get(nodeId) ?? 0) + 1)
  }
  return map
}

const tagCounts = computed(() =>
  groupByNode(categoryCountsQuery.data.value?.items ?? []),
)

const tagsTruncated = computed(
  () => (categoryCountsQuery.data.value?.next_cursor ?? null) !== null,
)

/**
 * 「N 素材 · N 分类」。
 *
 * 素材：直接 `node.asset_count`（接口必返字段，无「不知道」态；加载中整个
 * 卡片流还没渲染，用不上「—」）。不再有 200 条上限，所以也没有 `N+`。
 * 分类：查询成功才给数字，加载/失败显示「—」——**不拿 0 冒充知道**；
 * 分页没翻完时加 `+`，表示「至少这么多」。
 *
 * 分类只数根层（见 `categoryCountsQuery` 的注释），所以文案写「分类」，
 * 不写「标签」：说「标签」会让用户以为子层分类也算进来了。
 */
function countLabel(node: BusinessNodeView): string {
  const assetText = String(node.asset_count)
  const tagText = categoryCountsQuery.isSuccess.value
    ? `${tagCounts.value.get(node.node_id) ?? 0}${tagsTruncated.value ? '+' : ''}`
    : '—'
  return `${assetText} 素材 · ${tagText} 分类`
}

// ---------------------------------------------------------------------------
// 品牌展示名 / 副标题
// ---------------------------------------------------------------------------

/** `logo_rules` 是自由 `dict`，只有确实是非空字符串才拿来当名字。 */
function logoRuleName(brand: BrandView): string | null {
  const value = brand.logo_rules?.name
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : null
}

/**
 * 品牌卡的展示名。**绝不回落到裸 `brand_id`**：`nod_xxx` 是内部标识，
 * 显示出来像「品牌建坏了」。逐级回落到一个明确可读的占位。
 */
function brandLabel(brand: BrandView): string {
  return (
    nodeNames.value.get(brand.brand_id) ??
    logoRuleName(brand) ??
    brand.slogan?.trim() ??
    brand.industry?.trim() ??
    `品牌 ${brand.brand_id.slice(-6)}`
  )
}

/** 卡片左上角方块里的首字（原型 `b.name.slice(0,1)`）。 */
function brandInitial(brand: BrandView): string {
  return brandLabel(brand).slice(0, 1) || '品'
}

/** 原型 `<small>slogan · N 个项目</small>`。 */
function brandSubtitle(brand: BrandView): string {
  const slogan = brand.slogan?.trim()
  const count = projectsOf(brand.brand_id).length
  return slogan ? `${slogan} · ${count} 个项目` : `${count} 个项目`
}

function projectLabel(node: BusinessNodeView): string {
  const name = node.display_name?.trim()
  return name || `项目 ${node.node_id.slice(-6)}`
}

// ---------------------------------------------------------------------------
// 选中态：只影响本页的「当前查看」，不是全局品牌上下文
// ---------------------------------------------------------------------------

const selectedId = ref<string | null>(null)

function isCurrent(brand: BrandView): boolean {
  return brand.brand_id === selectedId.value
}

// ---------------------------------------------------------------------------
// 品牌表单：**新建与编辑共用一个弹窗**，字段顺序/label 严格照原型
// `renderBrandForm`（`docs/materials/SparkRise(2).html:1165-1180`）。
//
// 原型是一个独立视图（`新建品牌` / `编辑品牌：X` 两种标题同一个表单），
// 这里落成同一个 Dialog：新建走「先建节点再写档案」，编辑走「改名 + 写档案」，
// 用户看到的表单完全一致。
// ---------------------------------------------------------------------------

/**
 * 原型 8 字段在前（`name/slogan/tone/audience/banned/productViews/price/scene`），
 * 本项目后端有、原型没有的品牌级字段在后（`brand_colors/font_spec/industry/auth_channels`
 * + 中英禁用词拆分），保证不打断原型顺序。
 *
 * `product_views` 用 `'3' | '6'` 字符串：`<select>` 的 value 天生是字符串，
 * 转数字只会多一层来回转换。
 */
interface BrandForm {
  name: string
  slogan: string
  tone_tags: string
  target_audience: string
  banned_words_zh: string
  banned_words_en: string
  product_views: '3' | '6'
  price_info: string
  scene: string
  brand_colors: string
  font_spec: string
  industry: string
  auth_channels: string
}

/** 原型默认「6 视图」（`renderBrandForm` 的 `productViews:'6'`）。 */
function emptyForm(): BrandForm {
  return {
    name: '',
    slogan: '',
    tone_tags: '',
    target_audience: '',
    banned_words_zh: '',
    banned_words_en: '',
    product_views: '6',
    price_info: '',
    scene: '',
    brand_colors: '',
    font_spec: '',
    industry: '',
    auth_channels: '',
  }
}

const joinList = (value: readonly string[]) => value.join('、')
const splitList = (value: string) =>
  value
    .split(/[、,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)

/** 原型色卡正则（`renderBrandProfileTab` 的 `/#[0-9a-fA-F]{3,8}/g`）。 */
const COLOR_PATTERN = /#[0-9a-fA-F]{3,8}/g

/**
 * 品牌配色存 `brand_colors`（后端 `list[Any]`，原型是一个自由文本输入框）。
 * 抽到 hex 就按 hex 存数组，抽不到就整串当一个元素——原型不校验颜色，
 * 这里也不替用户判「这不是颜色」。
 */
function parseColors(value: string): string[] {
  const matched = value.match(COLOR_PATTERN)
  if (matched !== null && matched.length > 0) {
    return matched
  }
  const raw = value.trim()
  return raw ? [raw] : []
}

/**
 * 品牌名在节点 `display_name` 上（`asset_brand_profile` 没有 name 列，
 * 台账 `UE-verify-02`），表单里的名字不能从档案字段取。
 */
function brandName(brand: BrandView): string {
  return nodeNames.value.get(brand.brand_id) ?? logoRuleName(brand) ?? ''
}

function formOf(brand: BrandView): BrandForm {
  return {
    name: brandName(brand),
    slogan: brand.slogan ?? '',
    tone_tags: joinList(brand.tone_tags),
    target_audience: brand.target_audience ?? '',
    banned_words_zh: joinList(brand.banned_words_zh),
    banned_words_en: joinList(brand.banned_words_en),
    // 三个产品级字段由 `loadProductProfile` 按「归属项目」回填（见下）；
    // 新建品牌必然没有项目节点，所以这里先给原型默认值。
    product_views: '6',
    price_info: '',
    scene: '',
    brand_colors: joinList(
      brand.brand_colors.filter((item): item is string => typeof item === 'string'),
    ),
    font_spec: brand.font_spec ?? '',
    industry: brand.industry ?? '',
    auth_channels: joinList(brand.auth_channels),
  }
}

const form = reactive<BrandForm>(emptyForm())

/** 色卡预览圆点：抽不到 hex 时给原型默认双色（`renderBrandProfileTab`）。 */
const formSwatches = computed<string[]>(() =>
  (form.brand_colors.match(COLOR_PATTERN) ?? ['#6C4CF6', '#FF9A5B']).slice(0, 4),
)

/** 打开弹窗时的快照：与当前值不等即为脏。 */
const baseline = ref(JSON.stringify(form))
const dialogOpen = ref(false)
/** `null` = 新建；非 null = 编辑该品牌。 */
const editingBrand = ref<BrandView | null>(null)
const saving = ref(false)
const saveError = ref<string | null>(null)
/**
 * 品牌已存、但产品级资料（`AS-37`）写失败：品牌那段不能回滚，
 * 所以关弹窗 + 成功 toast 的同时用页面级 warning 说清「哪一半没成」。
 */
const productNotice = ref<{ text: string; raw: string } | null>(null)

const dialogTitle = computed(() =>
  editingBrand.value === null ? '新建品牌' : `编辑品牌：${brandName(editingBrand.value)}`,
)

/** 编辑对象的节点行：改名要它的行 `revision` 做 `If-Match`。 */
const editingNode = computed<BusinessNodeView | null>(() => {
  const brand = editingBrand.value
  return brand === null
    ? null
    : (allNodes.value.find((node) => node.node_id === brand.brand_id) ?? null)
})

const dirty = computed(() => dialogOpen.value && JSON.stringify(form) !== baseline.value)

/**
 * 脏守卫注册：`context.switchScope`（切库）会遍历全部 checker 统一确认；
 * 路由离开由下面的 `onBeforeRouteLeave` 复用同一个确认函数——
 * 两处用同一句话，用户不会看到两套措辞。
 */
const DIRTY_KEY = 'brands-profile-form'
context.registerDirty(DIRTY_KEY, () => dirty.value)
onBeforeUnmount(() => context.unregisterDirty(DIRTY_KEY))

function confirmLeave(): boolean {
  if (!dirty.value) {
    return true
  }
  return context.confirmDiscard(['品牌表单'])
}

onBeforeRouteLeave(() => confirmLeave())

function resetForm(next: BrandForm) {
  Object.assign(form, next)
  baseline.value = JSON.stringify(form)
  saveError.value = null
  fieldErrors.value = {}
}

// ---------------------------------------------------------------------------
// 产品级三字段的归属项目
//
// 图片视图 / 价格 / 消费场景在 `asset_product_profile` 里，主键是 `node_id`，
// 只能挂在**项目节点**上。品牌下没有项目时这三项无处可写——置灰并说明原因，
// 不做「猜一个节点写进去」这种事（DDL `db/ddl-DB-02.sql:550` 明确
// product_views 是「从原brand字段移入」，写回品牌节点是逆着 schema 走）。
// ---------------------------------------------------------------------------

/** 归属项目的节点 id；`null` = 未选（零项目或多项目且用户还没选）。 */
const productNodeId = ref<string | null>(null)
const productLoading = ref(false)
const productLoadError = ref<string | null>(null)
/** 编辑对象的 project 子节点——产品级资料的唯一合法落点。 */
const formProjectNodes = computed<BusinessNodeView[]>(() => {
  const brandId = editingBrand.value?.brand_id
  if (brandId === undefined) {
    return []
  }
  return allNodes.value.filter(
    (node) => node.node_type_code === 'project' && node.parent_node_id === brandId,
  )
})

const productFieldsEnabled = computed(() => formProjectNodes.value.length > 0)

/**
 * 该产品档案行当前的 `revision`，用作 PATCH 的 `If-Match`。
 *
 * 后端 `2b5f849` 起 `If-Match` 是**真乐观锁**（失配 409），而且
 * 「行不存在」只接受 `0`——传节点的 revision 会被 409 打回来。所以这个值
 * 必须来自 `GET .../profile`：有档案用档案行的 revision，没档案就是 0。
 */
const productProfileRevision = ref<Revision>('0')

/** 价格原文识别不出金额时给一行轻提示，不阻塞保存。 */
const priceHint = computed<string | null>(() =>
  form.price_info.trim() !== '' && parsePriceAmount(form.price_info) === null
    ? '未识别到金额，保存时不写入价格'
    : null,
)

/**
 * 上一次「从档案回填」之后的三字段快照。当前值 == 快照 = 用户没动过。
 *
 * 用它区分「切换项目该换成新项目的值」和「用户已经手填了、不能被异步回填冲掉」：
 * 后者是多项目场景下最常见的顺序（先填价格 → 被要求选项目 → 选完手填没了）。
 */
let productSnapshot = ''

function productFieldsNow(): string {
  return JSON.stringify([form.product_views, form.price_info, form.scene])
}

function applyProductFields(fields: Record<string, unknown>): void {
  form.product_views = viewsFromProfile(fields.product_views)
  const amount = amountFromProfile(fields.price_amount)
  form.price_info = amount === '' ? '' : `¥${amount}`
  form.scene = Array.isArray(fields.scenes) ? fields.scenes.map(String).join(' / ') : ''
  productSnapshot = productFieldsNow()
}

async function loadProductProfile(nodeId: string): Promise<void> {
  // 用户已经手填过就不回填：手填的值才是他要保存的
  const touched = productFieldsNow() !== productSnapshot
  productLoading.value = true
  productLoadError.value = null
  try {
    const view = await getNodeProfile(nodeId, 'product')
    productProfileRevision.value = view.revision
    if (!touched) {
      applyProductFields(view.fields)
    }
  } catch (error) {
    // 404 = 该项目还没有产品档案：首次写入，`If-Match` 必须是 0
    if (error instanceof ApiError && error.httpStatus === 404) {
      productProfileRevision.value = '0'
      if (!touched) {
        applyProductFields({})
      }
      return
    }
    productLoadError.value = humanMessage(error)
  } finally {
    productLoading.value = false
  }
}

/** 切换归属项目：没动过就换成新项目的数据，动过就保留用户输入。 */
function selectProductNode(nodeId: string | null): void {
  if (productNodeId.value === nodeId) {
    return
  }
  productNodeId.value = nodeId
  productLoadError.value = null
  productProfileRevision.value = '0'
  if (nodeId === null) {
    if (productFieldsNow() === productSnapshot) {
      applyProductFields({})
    }
    return
  }
  void loadProductProfile(nodeId)
}

function onProjectSelect(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  selectProductNode(value === '' ? null : value)
}

/** 只有一个项目时自动带出（用户不必手动选）；项目被删/切品牌时清掉失效绑定。 */
watch(
  formProjectNodes,
  (nodes) => {
    if (nodes.length === 1) {
      selectProductNode(nodes[0]!.node_id)
    } else if (
      productNodeId.value !== null &&
      !nodes.some((node) => node.node_id === productNodeId.value)
    ) {
      selectProductNode(null)
    }
  },
  { immediate: true },
)

function resetProductBinding(): void {
  productNodeId.value = null
  productProfileRevision.value = '0'
  productLoadError.value = null
  productNotice.value = null
  productSnapshot = productFieldsNow()
}

/** 打开弹窗前的准备态（要让「+ 新建品牌」自己转圈，不能点了没反应）。 */
const preparing = ref(false)

/**
 * 「+ 新建品牌」总是能进表单——不再因为「没有素材库」把人挡在门外。
 *
 * 打开前只需保证写接口要用的**范围**是齐的（`workspace_id`；库里如果有唯一
 * 的可用库就顺手选上，顺便让列表显示那个库的品牌）。**库不在这里建**：用户
 * 可能点了新建又取消，那时白留一个空库；建库放到保存时（见 `save`）。
 */
async function openCreateDialog() {
  if (preparing.value || !confirmLeave()) {
    return
  }
  scopeNotice.value = null
  preparing.value = true
  try {
    const blocked = await prepareScopeForNewBrand()
    if (blocked !== null) {
      scopeNotice.value = blocked
      return
    }
  } finally {
    preparing.value = false
  }
  editingBrand.value = null
  resetForm(emptyForm())
  resetProductBinding()
  dialogOpen.value = true
}

/** 范围没备齐时的页面级提示（权限 / 多个库 / 探测失败），不静默失败。 */
const scopeNotice = ref<string | null>(null)

/** `context.switchScope` 的统一包法：取消（脏草稿）与失败各说一句人话。 */
async function switchScopeSafely(selection: {
  tenantId: string
  workspaceId?: string | null
  libraryId?: string | null
}): Promise<string | null> {
  try {
    await context.switchScope(selection)
    return null
  } catch (error) {
    if (error instanceof ApiError && error.kind === 'abort') {
      return '范围没有切换成功（已取消），请稍后重试。'
    }
    return `当前素材库没有设置成功：${humanMessage(error)}`
  }
}

/**
 * 打开新建弹窗前把范围备齐。返回 `null` 表示可以继续，字符串是给用户看的原因。
 *
 * 三种情况：
 * 1. 会话里已有库 → 什么都不做（一条请求都不发）；
 * 2. 库和工作空间都没有 → 用 `AC-05` 探一次候选工作空间：只有一个就自动选上，
 *    多个/零个如实说（不能替用户挑工作空间）；
 * 3. 有工作空间但没有库 → 看库里到底有没有可用的：唯一一个就选中它（注册时
 *    建的那个，不该再建第二个）；多个就让用户去「素材库」页点选；零个留给保存
 *    时自动建（不在这里建，见 `openCreateDialog` 的说明）。
 */
async function prepareScopeForNewBrand(): Promise<string | null> {
  if (!canManageAssets.value) {
    return `当前账号缺少 ${CAPABILITY.ASSET_MANAGE} 能力，无法自动准备素材库：请联系租户管理员开通素材库或授予该能力。`
  }
  const tenantId = session.tenantId
  if (!tenantId) {
    return '当前会话还没有可用的租户，请重新登录后再试。'
  }

  if (!session.libraryId && !session.workspaceId) {
    let workspaces: WorkspaceBrief[]
    try {
      const result = await probeAvailableWorkspaces({
        tenantId,
        // 会话里本来就是空的，原样传 null 不会清掉任何已有选择
        workspaceId: null,
        libraryId: null,
      })
      workspaces = result.available.workspaces.filter((item) => item.status === 'active')
    } catch (error) {
      return `读取工作空间失败：${humanMessage(error)}`
    }
    if (workspaces.length === 0) {
      return '当前账号在该租户下没有可用的工作空间，请联系租户管理员开通后再试。'
    }
    if (workspaces.length > 1) {
      return `当前租户下有 ${workspaces.length} 个可用工作空间，无法自动判断新品牌该落在哪一个；请联系租户管理员只保留一个后再试。`
    }
    const failed = await switchScopeSafely({
      tenantId,
      workspaceId: workspaces[0]!.workspace_id,
      libraryId: null,
    })
    if (failed !== null) {
      return failed
    }
  }

  if (session.libraryId) {
    return null
  }

  let enabled: LibraryView[]
  try {
    enabled = await listEnabledLibraries()
  } catch (error) {
    return `读取素材库失败：${humanMessage(error)}`
  }
  if (enabled.length > 1) {
    return `当前有 ${enabled.length} 个可用的素材库，系统不会替你选：请先到「素材库」页点选要用的那个（会标成「当前库」），再回来新建品牌。`
  }
  if (enabled.length === 1) {
    // 注册时已经建好库了，这里只是把它选成当前库，不再新建第二个
    return switchScopeSafely({
      tenantId,
      workspaceId: session.workspaceId,
      libraryId: enabled[0]!.library_id,
    })
  }
  // 一个可用库都没有：保存时自动建（`resolveLibraryForNewBrand`）
  return null
}

function openEditDialog(brand: BrandView) {
  if (editingBrand.value?.brand_id !== brand.brand_id && !confirmLeave()) {
    return
  }
  selectedId.value = brand.brand_id
  editingBrand.value = brand
  resetForm(formOf(brand))
  resetProductBinding()
  dialogOpen.value = true
}

/** 保存要前置树版本（`AS-02` 的 `tree_revision` 恒为 null，只能走 `AS-38`）。 */
const saveContextQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(
      context.scopeKey,
      'asset',
      'business-context',
      editingBrand.value?.brand_id ?? '-',
    ),
  ),
  queryFn: () => getBusinessContext(editingBrand.value!.brand_id, libraryId.value),
  enabled: computed(() => canManage.value && editingBrand.value !== null),
})

const saveTreeRevision = computed(() => saveContextQuery.data.value?.tree_revision ?? null)

/**
 * 保存反馈：原型是「关弹窗 + 回到品牌列表」，列表页需要一个说得清的落地提示。
 * 用页面内 `role="status"` 而不是弹 `alert`：不打断、可被读屏播报、4s 自清。
 */
const toast = ref<string | null>(null)
let toastTimer: ReturnType<typeof setTimeout> | null = null

function showToast(text: string) {
  toast.value = text
  if (toastTimer !== null) {
    clearTimeout(toastTimer)
  }
  toastTimer = setTimeout(() => {
    toast.value = null
  }, 4000)
}

onBeforeUnmount(() => {
  if (toastTimer !== null) {
    clearTimeout(toastTimer)
  }
})

/** 保存成功后的统一收尾：关弹窗 + 关掉编辑态 + toast。 */
function finishSave(brand: BrandView, name: string) {
  dialogOpen.value = false
  editingBrand.value = null
  selectedId.value = brand.brand_id
  resetForm(emptyForm())
  showToast(`品牌已保存：${name}`)
}

/**
 * 原型三个必填（`品牌名称 *` / `调性标签 *` / `目标人群 *`）。
 * 禁用词在原型 A 的 `renderBrandForm` 里**没有** `*`（只有品牌档案 tab 才有），按 A 走。
 */
interface BrandFieldErrors {
  name?: string
  tone?: string
  audience?: string
  project?: string
}

/**
 * 逐字段校验：不仅返回第一条错误文案，还告诉模板是哪一栏错——
 * 用户反馈「填写了标签还是不能添加」的根因是必填列表里有「调性标签」，
 * 而用户填的是品牌名称旁的「Slogan」/误把「行业」当标签；只在底部
 * 红字写「请填写调性标签」时，用户看不出该填哪一格。所以红框 + 字段内红字。
 */
function validateFields(): BrandFieldErrors {
  const errors: BrandFieldErrors = {}
  if (!form.name.trim()) {
    errors.name = '请填写品牌名称'
  }
  if (!form.tone_tags.trim()) {
    errors.tone = '请填写调性标签'
  }
  if (!form.target_audience.trim()) {
    errors.audience = '请填写目标人群'
  }
  // 有多个项目又没选归属项目、但三项产品级字段已经填了内容 → 必须让用户说清写到哪。
  // 三项全空就不拦：只改品牌级字段的人不该因为「没选项目」被卡住。
  if (
    formProjectNodes.value.length > 1 &&
    productNodeId.value === null &&
    hasProductInput({
      productViews: form.product_views,
      priceInfo: form.price_info,
      scene: form.scene,
    })
  ) {
    errors.project = '请选择这三个产品字段归属的项目'
  }
  return errors
}

/**
 * 新建：先建 `brand` 节点（挂库根下），返回 node_id 与建节点后的树版本。
 *
 * 坐标全部来自 `library` 而不是全局 `libraryId`：库是本次保存刚自动建出来的
 * 时候，会话里的「当前库」还没切过去（切范围要等弹窗关掉，否则会被脏表单确认
 * 拦下），所以这里必须用显式的 `library_id` 写。
 */
async function createBrandNode(
  name: string,
  library: BrandLibrary,
): Promise<{ nodeId: string; revision: Revision }> {
  const node = await createBusinessNode(
    {
      node_type_code: 'brand',
      display_name: name,
      // 必须给父级：parent 为空的节点每库只能有一个（库根）
      parent_node_id: library.rootNodeId,
      expected_tree_revision: library.treeRevision,
    },
    library.libraryId,
  )
  return { nodeId: node.node_id, revision: node.tree_revision }
}

/** 品牌已存、但素材库还没设成「当前库」时留在页面上的提示（可重试）。 */
const libraryNotice = ref<{ text: string; raw: string } | null>(null)
const pendingLibrary = ref<BrandLibrary | null>(null)
const adoptingLibrary = ref(false)

/**
 * 把刚建好的素材库设为会话里的「当前库」。
 *
 * **只能在弹窗关掉、表单 reset 之后调用**：`context.switchScope` 会先跑
 * 脏草稿确认（`context.ts: collectDirty`），表单还脏的时候调它会弹一个
 * 「存在未保存的草稿」——用户刚点完保存，这是莫名其妙的一问。
 * 失败不装作成功：品牌与库都已经在服务端存在，只是这页还没切过去。
 */
async function adoptCreatedLibrary(library: BrandLibrary): Promise<void> {
  pendingLibrary.value = library
  adoptingLibrary.value = true
  scopeNotice.value = null
  try {
    const tenantId = session.tenantId
    const workspaceId = session.workspaceId
    if (!tenantId || !workspaceId) {
      throw new BrandLibraryError('会话缺少租户或工作空间信息')
    }
    await context.switchScope({ tenantId, workspaceId, libraryId: library.libraryId })
    libraryNotice.value = null
    pendingLibrary.value = null
    await refreshScoped()
  } catch (error) {
    libraryNotice.value = {
      text: `品牌已保存，但素材库「${library.libraryName}」还没设为当前库：${
        error instanceof BrandLibraryError ? error.message : humanMessage(error)
      }`,
      raw: rawCodeOf(error),
    }
  } finally {
    adoptingLibrary.value = false
  }
}

/**
 * 编辑：品牌名挂在节点 `display_name` 上，改名必须 `PATCH` 节点
 * （`If-Match` 带节点行 `revision`，不是库树版本）。名字没变就不发请求。
 */
async function renameBrandNode(brand: BrandView, name: string): Promise<string | null> {
  const node = editingNode.value
  if (node === null || node.display_name === name) {
    return brand.brand_id
  }
  await patchBusinessNode(
    node.node_id,
    { display_name: name },
    { libraryId: libraryId.value, revision: node.revision },
  )
  return brand.brand_id
}

/**
 * 写产品级资料到归属项目节点。
 *
 * 两种情况跳过：没选归属项目、三项全空（没有可写的东西）。
 * 写失败**不往外抛**：品牌那段已经存下了，抛出去会让页面显示「保存失败」——
 * 那是谎话。改成页面级 warning 说清「品牌存了、产品级没存」。
 */
async function saveProductProfile(): Promise<void> {
  const nodeId = productNodeId.value
  if (
    nodeId === null ||
    !hasProductInput({
      productViews: form.product_views,
      priceInfo: form.price_info,
      scene: form.scene,
    })
  ) {
    return
  }
  // 读不到档案行就拿不到它真实的 revision，盲写会覆盖别人的改动——宁可不写
  if (productLoadError.value !== null) {
    productNotice.value = {
      text: `品牌已保存，但读不到该项目的产品档案，为免覆盖已跳过：${productLoadError.value}`,
      raw: 'profile-load-failed',
    }
    return
  }
  try {
    const view = await patchNodeProfile(
      nodeId,
      {
        profile_kind: 'product',
        fields: buildProductFields({
          productViews: form.product_views,
          priceInfo: form.price_info,
          scene: form.scene,
        }),
      },
      { libraryId: libraryId.value, revision: productProfileRevision.value },
    )
    productProfileRevision.value = view.revision
  } catch (error) {
    productNotice.value = {
      text: `品牌已保存，但产品级资料写入失败：${humanMessage(error)}`,
      raw: rawCodeOf(error),
    }
  }
}

const fieldErrors = ref<BrandFieldErrors>({})

/** 用户改了任意字段就清掉该字段的红框（避免改完还挂着旧错误）。 */
function clearFieldError(field: keyof BrandFieldErrors): void {
  if (fieldErrors.value[field] !== undefined) {
    const next = { ...fieldErrors.value }
    delete next[field]
    fieldErrors.value = next
  }
  if (saveError.value !== null && Object.keys(fieldErrors.value).length === 0) {
    saveError.value = null
  }
}

async function save() {
  saveError.value = null
  const errors = validateFields()
  fieldErrors.value = errors
  const invalid = errors.name ?? errors.tone ?? errors.audience ?? errors.project ?? null
  if (invalid !== null) {
    saveError.value = invalid
    return
  }
  fieldErrors.value = {}
  const target = editingBrand.value
  const name = form.name.trim()
  saving.value = true
  /** 本次保存里自动建出来的库（`null` = 沿用了已有库）。 */
  let createdLibrary: BrandLibrary | null = null
  try {
    let brandId: string
    let ifMatch: Revision | null
    /** 这次三段落要写到哪个库：默认是会话里的当前库。 */
    let targetLibraryId = libraryId.value
    if (target === null) {
      let library: BrandLibrary
      try {
        library = await resolveLibraryForNewBrand({
          libraryId: libraryId.value,
          rootNodeId: libraryRoot.value?.node_id ?? null,
          treeRevision: nodesTreeRevision.value,
        })
      } catch (error) {
        saveError.value =
          error instanceof BrandLibraryError ? error.message : humanMessage(error)
        return
      }
      targetLibraryId = library.libraryId
      createdLibrary = library.created ? library : null
      const created = await createBrandNode(name, library)
      brandId = created.nodeId
      ifMatch = created.revision
    } else {
      const kept = await renameBrandNode(target, name)
      if (kept === null) {
        return
      }
      brandId = kept
      // 没有树版本时不带 If-Match（后端 `if_match_optional` 允许），带了才有并发保护
      ifMatch = target.revision
    }

    try {
      const updated = await upsertBrand(
        {
          brand_id: brandId,
          slogan: form.slogan || null,
          industry: form.industry || null,
          target_audience: form.target_audience || null,
          tone_tags: splitList(form.tone_tags),
          banned_words_zh: splitList(form.banned_words_zh),
          banned_words_en: splitList(form.banned_words_en),
          brand_colors: parseColors(form.brand_colors),
          auth_channels: splitList(form.auth_channels),
          font_spec: form.font_spec || null,
        },
        ifMatch,
        targetLibraryId,
      )
      await saveProductProfile()
      finishSave(updated, name)
      if (createdLibrary !== null) {
        // 弹窗已关、表单已 reset（脏标记为假）→ 这时切「当前库」不会触发脏确认
        await adoptCreatedLibrary(createdLibrary)
      } else {
        await refreshScoped()
      }
      void saveContextQuery.refetch()
    } catch (error) {
      // 新建的中间态：节点已建、档案没写成。两段写之间没有事务，
      // 静默留下一个没有档案的节点 = 用户以为品牌建好了却看不到，必须说出来。
      if (target !== null) {
        throw error
      }
      pendingNode.value = { nodeId: brandId, name, libraryId: targetLibraryId }
      archiveNotice.value = {
        text: `品牌节点已创建（${name}），档案保存失败：${humanMessage(error)}，可重试保存档案`,
        raw: rawCodeOf(error),
      }
      dialogOpen.value = false
      editingBrand.value = null
      resetForm(emptyForm())
      if (createdLibrary !== null) {
        // 库也建了：同样等弹窗关掉后再切过去，别把库和节点留在用户看不见的地方
        await adoptCreatedLibrary(createdLibrary)
      } else {
        await refreshScoped()
      }
    }
  } catch (error) {
    const message = humanMessage(error)
    // 库已建、品牌节点没建：库是服务端真实存在的，不能说「什么都没发生」。
    // 不在这里切范围（弹窗还开着、表单是脏的，会被脏确认拦下），
    // 直接说清状态——用户再点一次保存会走「复用唯一可用库」那条分支，不会重复建库。
    saveError.value =
      createdLibrary === null
        ? message
        : `${message}（素材库「${createdLibrary.libraryName}」已创建，重试保存会继续使用它）`
  } finally {
    saving.value = false
  }
}

// ---------------------------------------------------------------------------
// 新建品牌：两条路
//   A. 本次新建 brand 节点（默认）——原型「填个名字就能新建品牌」
//   B. 挂到业务树里已有的 brand 节点（节点已存在、只想补档案）
// ---------------------------------------------------------------------------

/**
 * 错误文案规范（`RO-err-01`）：正文给**人话**，原始码放 `title`。
 */
function humanMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return '操作未完成，请稍后重试'
  }
  const message = error.message.trim()
  return message && message !== UNKNOWN_ERROR_MESSAGE ? message : errorCodeLabel(error.code)
}

/** 原始标识（码 / reason / trace_id），只进 `title`，不进正文。 */
function rawCodeOf(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return 'NETWORK'
  }
  return [error.code, error.reason, error.traceId].filter(Boolean).join(' · ')
}

const createError = ref<string | null>(null)
const createErrorRaw = ref<string | null>(null)
const creating = ref(false)

/**
 * 「节点已建、档案没写成」的中间态：两段写之间没有事务，失败必须**说出来**
 * 并给出重试入口，否则静默留下一个没有档案的品牌节点。
 *
 * 带上 `libraryId`：节点可能建在本次刚自动建出的库里（会话还没切到它），
 * 重试写档案时必须显式指定同一个库，否则会按「会话里的当前库」写错库。
 */
const pendingNode = ref<{ nodeId: string; name: string; libraryId: string | null } | null>(null)
const archiveNotice = ref<{ text: string; raw: string } | null>(null)

/** 候选节点 = 业务树里 `node_type_code === 'brand'` 且还没有档案的节点。 */
const candidates = computed(() => {
  const withProfile = new Set(brands.value.map((brand) => brand.brand_id))
  return allNodes.value.filter(
    (node) => node.node_type_code === 'brand' && !withProfile.has(node.node_id),
  )
})

/**
 * 「挂到业务树里已有的 brand 节点」：这类节点已经有名字，档案表里没行就
 * 在 `/brands` 里彻底看不见，所以单独留一个节点选择器；选中后落到**同一个**
 * 品牌表单（标题是「编辑品牌：X」），不在新建弹窗里塞第二套字段。
 */
const pickerOpen = ref(false)

function openPicker() {
  createError.value = null
  createErrorRaw.value = null
  pickerOpen.value = true
}

/** 给选中节点先补一份空档案（`AS-01`，body 只要 `brand_id`），再进表单。 */
async function startCreate(nodeId: string) {
  createError.value = null
  createErrorRaw.value = null
  creating.value = true
  try {
    const brand = await upsertBrand({ brand_id: nodeId })
    pickerOpen.value = false
    openEditDialog(brand)
    await refreshScoped()
  } catch (error) {
    createError.value = humanMessage(error)
    createErrorRaw.value = rawCodeOf(error)
  } finally {
    creating.value = false
  }
}

/** 写操作都会 bump 库树版本：把本页所有带范围的快照置为过期。 */
async function refreshScoped() {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['scope'] }),
    brandsQuery.refetch(),
    brandNodesQuery.refetch(),
  ])
}

/**
 * 重试写档案（节点已经在了）。**不带** `If-Match`：首次失败后树版本可能已被
 * 其他操作推进，拿旧版本重试只会换来 409，而用户要的是把档案补上。
 */
async function retryArchive() {
  const pending = pendingNode.value
  if (pending === null) {
    return
  }
  creating.value = true
  try {
    const brand = await upsertBrand({ brand_id: pending.nodeId }, null, pending.libraryId)
    pendingNode.value = null
    archiveNotice.value = null
    selectedId.value = brand.brand_id
    showToast(`品牌已保存：${pending.name}`)
    await refreshScoped()
  } catch (error) {
    archiveNotice.value = {
      text: `品牌节点已创建（${pending.name}），档案保存失败：${humanMessage(error)}，可重试保存档案`,
      raw: rawCodeOf(error),
    }
  } finally {
    creating.value = false
  }
}

// ---------------------------------------------------------------------------
// 项目：品牌节点的子节点（`node_type_code === 'project'`）
// ---------------------------------------------------------------------------

// 删除项目（AS-34 影响集预览 + AS-35 原子执行；后端已实现，这里只是接线）
const deleteProjectOpen = ref(false)
const deleteProjectTarget = ref<BusinessNodeView | null>(null)
const deleteProjectPreview = ref<HierarchyPreviewView | null>(null)
const deleteProjectLoading = ref(false)
const deleteProjectExecuting = ref(false)
const deleteProjectError = ref<string | null>(null)
const deleteProjectErrorRaw = ref<string | null>(null)

async function openDeleteProject(project: BusinessNodeView) {
  deleteProjectError.value = null
  deleteProjectErrorRaw.value = null
  deleteProjectPreview.value = null
  deleteProjectTarget.value = project
  deleteProjectOpen.value = true
  const revision = nodesTreeRevision.value
  if (revision === null) {
    deleteProjectError.value = '取不到库树版本，请刷新后重试'
    deleteProjectErrorRaw.value = 'business-nodes 未返回 tree_revision'
    return
  }
  deleteProjectLoading.value = true
  try {
    deleteProjectPreview.value = await createHierarchyChangePreview(
      {
        operation: 'retire_node',
        target_id: project.node_id,
        expected_tree_revision: revision,
      },
      libraryId.value,
    )
  } catch (error) {
    deleteProjectError.value = humanMessage(error)
    deleteProjectErrorRaw.value = rawCodeOf(error)
  } finally {
    deleteProjectLoading.value = false
  }
}

async function confirmDeleteProject() {
  const preview = deleteProjectPreview.value
  if (!preview || !preview.executable) {
    return
  }
  deleteProjectExecuting.value = true
  deleteProjectError.value = null
  deleteProjectErrorRaw.value = null
  try {
    await createHierarchyChange(
      {
        preview_token: preview.preview_token,
        expected_tree_revision: preview.expected_tree_revision,
      },
      libraryId.value,
    )
    deleteProjectOpen.value = false
    await refreshScoped()
  } catch (error) {
    deleteProjectError.value = humanMessage(error)
    deleteProjectErrorRaw.value = rawCodeOf(error)
  } finally {
    deleteProjectExecuting.value = false
  }
}

const projectOpen = ref(false)
const projectSaving = ref(false)
const projectError = ref<string | null>(null)
const projectErrorRaw = ref<string | null>(null)
const projectName = ref('')
/** 新项目的父节点（品牌节点 id）。 */
const projectParentId = ref<string | null>(null)
/** `null` = 新建；非 null = 改名的目标（同时提供 PATCH 的 `If-Match` 行版本）。 */
const editingProject = ref<BusinessNodeView | null>(null)

function openProjectDialog(brandId: string, node: BusinessNodeView | null) {
  projectParentId.value = brandId
  editingProject.value = node
  projectName.value = node?.display_name ?? ''
  projectError.value = null
  projectErrorRaw.value = null
  projectOpen.value = true
}

async function saveProjectForm() {
  projectError.value = null
  projectErrorRaw.value = null
  const name = projectName.value.trim()
  if (!name) {
    // 原型文案：空名称前端先拦，不发请求
    projectError.value = '请填写项目名称'
    return
  }
  const parentId = projectParentId.value
  if (parentId === null) {
    return
  }
  projectSaving.value = true
  try {
    if (editingProject.value !== null) {
      // PATCH 只放后端真正接受的字段：`display_name` / `sort_order`
      await patchBusinessNode(
        editingProject.value.node_id,
        { display_name: name },
        { libraryId: libraryId.value, revision: editingProject.value.revision },
      )
    } else {
      const revision = nodesTreeRevision.value
      if (revision === null) {
        projectError.value = '取不到库树版本，请刷新后重试'
        projectErrorRaw.value = 'business-nodes 未返回 tree_revision'
        return
      }
      await createBusinessNode(
        {
          node_type_code: 'project',
          display_name: name,
          parent_node_id: parentId,
          expected_tree_revision: revision,
        },
        libraryId.value,
      )
    }
    projectOpen.value = false
    await refreshScoped()
  } catch (error) {
    projectError.value = humanMessage(error)
    projectErrorRaw.value = rawCodeOf(error)
  } finally {
    projectSaving.value = false
  }
}

/** 进素材库并**用该节点过滤**（`/assets` 读 `business_node_id` 作初始筛选）。 */
function openProjectAssets(node: BusinessNodeView) {
  if (!confirmLeave()) {
    return
  }
  void router.push({ path: '/assets', query: { business_node_id: node.node_id } })
}

/**
 * 「该品牌全部素材」：把**品牌节点**当过滤条件。
 *
 * 后端 `GET /assets?business_node_id=` 是**子树**语义（闭包表展开
 * `asset/api/routes/assets.py: list_assets`），所以带品牌节点=该品牌下所有
 * 项目的素材；不带 `business_node_id`=整个库。
 */
function openBrandAssets(brand: BrandView) {
  if (!confirmLeave()) {
    return
  }
  void router.push({ path: '/assets', query: { business_node_id: brand.brand_id } })
}

/** 「整个素材库」：不带 `business_node_id` 进素材库页 = 全库全部素材。 */
function openLibraryAssets() {
  if (!confirmLeave()) {
    return
  }
  void router.push({ path: '/assets' })
}

/**
 * 「标签」：标签树面板在 `/assets`（另一处实现），这里先跳过去并按项目过滤，
 * 同时说清楚「标签在哪」——不做点了没反应的按钮。
 */
const tagHintNode = ref<BusinessNodeView | null>(null)
const tagHintOpen = computed({
  get: () => tagHintNode.value !== null,
  set: (open: boolean) => {
    if (!open) {
      tagHintNode.value = null
    }
  },
})

function openTagHint(node: BusinessNodeView) {
  tagHintNode.value = node
}

function goTagHint() {
  const node = tagHintNode.value
  if (!node) {
    return
  }
  tagHintOpen.value = false
  openProjectAssets(node)
}

// ---------------------------------------------------------------------------
// 退役（AS-03）：必须带 expected_tree_revision
// ---------------------------------------------------------------------------

const retireTarget = ref<BrandView | null>(null)
const retiring = ref(false)
const retireError = ref<string | null>(null)
const retireNote = ref<string | null>(null)
const retireDisposition = ref<'block' | 'retire_references'>('block')

const retireOpen = computed({
  get: () => retireTarget.value !== null,
  set: (open: boolean) => {
    if (!open) {
      retireTarget.value = null
      retireError.value = null
    }
  },
})

const retireContextQuery = useQuery({
  queryKey: computed(() =>
    scopedQueryKey(
      context.scopeKey,
      'asset',
      'business-context',
      retireTarget.value?.brand_id ?? '-',
    ),
  ),
  queryFn: () => getBusinessContext(retireTarget.value!.brand_id, libraryId.value),
  enabled: computed(() => canManage.value && retireTarget.value !== null),
})

const retireTreeRevision = computed(() => retireContextQuery.data.value?.tree_revision ?? null)

const retirePendingNote = computed(() => {
  if (retireTarget.value === null) {
    return ''
  }
  if (retireContextQuery.isPending.value) {
    return '正在取库树版本…'
  }
  if (retireTreeRevision.value === null) {
    return '取不到库树版本，无法安全退役'
  }
  return `库树版本 ${retireTreeRevision.value}`
})

function openRetire(brand: BrandView) {
  retireError.value = null
  retireTarget.value = brand
}

async function confirmRetire() {
  const target = retireTarget.value
  const revision = retireTreeRevision.value
  if (!target || revision === null) {
    return
  }
  retiring.value = true
  retireError.value = null
  try {
    const result = await requestBrandRetirement(target.brand_id, {
      expected_tree_revision: revision,
      reference_disposition: retireDisposition.value,
    })
    retireNote.value = `${result.note || '退役已受理'}（状态：${result.status}）`
    retireTarget.value = null
    if (selectedId.value === target.brand_id) {
      selectedId.value = null
    }
    if (editingBrand.value?.brand_id === target.brand_id) {
      dialogOpen.value = false
      editingBrand.value = null
      resetForm(emptyForm())
    }
    await refreshScoped()
  } catch (error) {
    retireError.value = error instanceof ApiError ? error.message : '退役未完成，请稍后重试'
  } finally {
    retiring.value = false
  }
}

// ---------------------------------------------------------------------------
// 列表刷新时同步弹窗里的品牌快照（改名/退役后卡片与弹窗不能各说一套）
// ---------------------------------------------------------------------------

watch(brands, (items) => {
  const target = editingBrand.value
  if (target !== null && !items.some((brand) => brand.brand_id === target.brand_id)) {
    dialogOpen.value = false
    editingBrand.value = null
    resetForm(emptyForm())
  }
})
</script>

<template>
  <div class="sr-brands">
    <!-- 页头（原型 pageHead，`SparkRise(2).html:1154-1156`） -->
    <header class="page-head">
      <div>
        <h1>品牌项目管理</h1>
        <p class="sub">管理多个品牌与各品牌下的项目素材库，点击项目进入品牌素材库管理</p>
      </div>
      <div class="row">
        <Button variant="ghost" @click="openLibraryAssets()">整个素材库</Button>
        <Button
          variant="primary"
          :loading="preparing"
          :disabled="writeBlocked"
          :disabled-reason="writeBlocked ? WRITE_BLOCKED_REASON : undefined"
          @click="openCreateDialog()"
        >
          + 新建品牌
        </Button>
      </div>
    </header>

    <States
      v-if="!canManage"
      kind="permission"
      title="没有查看品牌档案的权限"
      :description="`需要 ${CAPABILITY.BRAND_PROFILE} 能力；能力由租户管理员配置，如需开通请联系管理员。`"
    />

    <!-- 打不开新建表单的原因（缺能力 / 多个库 / 探测失败）：放在权限态之外，
         任何一种角色点了「+ 新建品牌」都必须有个说法，不能点了没反应 -->
    <p v-if="scopeNotice" class="sr-banner sr-banner--warning" role="alert">
      {{ scopeNotice }}
    </p>

    <template v-else>
      <p class="hint">
        共 {{ brands.length }} 个品牌 · 点击任意项目即可进入该项目的素材库
      </p>

      <!-- 保存成功的落地提示（原型是保存后回到品牌列表） -->
      <p v-if="toast" class="bm-toast" role="status">{{ toast }}</p>

      <p v-if="writeBlocked" class="sr-banner sr-banner--warning" role="status">
        会话已恢复但写凭证缺失：可以浏览，保存/退役会失败，需要重新登录。
      </p>

      <!-- 「节点已建、档案没写成」必须留在页面上：关掉弹窗也不能丢这条消息 -->
      <p
        v-if="archiveNotice"
        class="sr-banner sr-banner--warning"
        role="alert"
        :title="archiveNotice.raw"
      >
        {{ archiveNotice.text }}
        <Button :loading="creating" @click="retryArchive()">重试保存档案</Button>
      </p>

      <!-- 品牌已存，只是刚建好的素材库还没设成当前库：如实说，并给重试 -->
      <p
        v-if="libraryNotice"
        class="sr-banner sr-banner--warning"
        role="alert"
        :title="libraryNotice.raw"
      >
        {{ libraryNotice.text }}
        <Button
          v-if="pendingLibrary"
          :loading="adoptingLibrary"
          @click="adoptCreatedLibrary(pendingLibrary)"
        >
          重试
        </Button>
      </p>

      <!-- 品牌已存、产品级资料没存：两段是两次写入，不能只说「保存成功」 -->
      <p
        v-if="productNotice"
        class="sr-banner sr-banner--warning"
        role="alert"
        :title="productNotice.raw"
      >
        {{ productNotice.text }}
      </p>

      <p v-if="retireNote" class="sr-banner sr-banner--success" role="status">{{ retireNote }}</p>

      <!-- 还没有素材库：照原型摆空态。**不再要求先建库**——点「+ 新建品牌」直接
           填表，素材库在保存时自动准备好（没有就建，已有就复用）。
           这一支必须排在 isPending 之前（vue-query v5 里被 enabled 关掉的查询 isPending 恒 true） -->
      <div v-if="!libraryId" class="bm-empty-state" data-testid="brands-no-library">
        <p><b>暂无品牌档案</b></p>
        <p class="muted">管理多个品牌与各品牌下的项目素材库，点击项目进入素材库管理。</p>
        <p class="muted">
          直接点右上角「+ 新建品牌」开始填写；素材库会在保存时自动准备好，你不需要先建库。
        </p>
      </div>

      <States v-else-if="brandsQuery.isPending.value" kind="loading" title="加载品牌…" />

      <States
        v-else-if="listError"
        kind="error"
        :title="listError.message"
        :trace-id="listError.traceId"
        retryable
        @retry="brandsQuery.refetch()"
      />

      <!-- 空态：只说清「这里还没有档案」，不放按钮——新建入口在页头（原型 pageHead
           `SparkRise(2).html:1154-1156` 的「+ 新建品牌」是唯一入口），文案即原型副题 -->
      <div v-else-if="brands.length === 0" class="bm-empty-state">
        <p><b>这个库还没有品牌档案</b></p>
        <p class="muted">管理多个品牌与各品牌下的项目素材库，点击项目进入素材库管理。</p>
        <div v-if="candidates.length > 0" class="row">
          <Button
            :disabled="writeBlocked"
            :disabled-reason="writeBlocked ? WRITE_BLOCKED_REASON : undefined"
            @click="openPicker()"
          >
            选择品牌节点并填档案
          </Button>
        </div>
      </div>

      <!-- 纵向品牌卡片流（原型 `.bm-list` > `.bm-brand` > `.bm-projects` > `.bm-proj`） -->
      <div v-else class="bm-list">
        <article
          v-for="brand in brands"
          :key="brand.brand_id"
          class="bm-brand"
          :class="{ cur: isCurrent(brand) }"
          :data-brand-id="brand.brand_id"
        >
          <div class="bm-head">
            <span class="sw" aria-hidden="true">{{ brandInitial(brand) }}</span>
            <div class="meta">
              <b>{{ brandLabel(brand) }}</b>
              <small>{{ brandSubtitle(brand) }}</small>
            </div>
            <span v-if="isCurrent(brand)" class="chip">当前查看</span>
            <!-- 该品牌全部素材：品牌节点作过滤（后端子树语义），不必先点进某个项目 -->
            <Button variant="ghost" class="bm-link" @click="openBrandAssets(brand)">全部素材</Button>
            <Button variant="ghost" class="bm-link" @click="openEditDialog(brand)">编辑</Button>
            <Button
              variant="ghost"
              class="bm-link"
              :disabled="writeBlocked"
              :disabled-reason="writeBlocked ? WRITE_BLOCKED_REASON : undefined"
              @click="openRetire(brand)"
            >
              删除
            </Button>
          </div>

          <p class="bm-label">项目（点击进入素材库管理）</p>

          <div class="bm-projects">
            <p v-if="projectsOf(brand.brand_id).length === 0" class="bm-empty">
              该品牌下还没有项目。项目是品牌节点的子节点，素材按节点归属。
            </p>
            <div v-for="project in projectsOf(brand.brand_id)" :key="project.node_id" class="bm-proj">
              <Button class="bm-enter" variant="ghost" @click="openProjectAssets(project)">
                <b>{{ projectLabel(project) }}</b>
                <span class="count">{{ countLabel(project) }}</span>
                <span class="go">进入素材库 →</span>
              </Button>
              <Button variant="ghost" class="bm-link" @click="openTagHint(project)">标签</Button>
              <Button variant="ghost" class="bm-link" @click="openProjectDialog(brand.brand_id, project)">
                编辑
              </Button>
              <Button variant="ghost" class="bm-link" @click="openDeleteProject(project)">
                删除
              </Button>
            </div>
          </div>

          <Button
            class="bm-new-project"
            variant="ghost"
            :disabled="writeBlocked"
            :disabled-reason="writeBlocked ? WRITE_BLOCKED_REASON : undefined"
            @click="openProjectDialog(brand.brand_id, null)"
          >
            + 新建项目
          </Button>
        </article>

        <p v-if="nodesTruncated" class="muted bm-truncated">
          业务树节点超过 {{ NODE_FETCH_CEILING }} 个，这里可能没列全（前端按页拉取）。
        </p>

        <!-- 只有 `next_cursor` 非 null 才可能出现下一页 -->
        <div v-if="nextCursor !== null" class="bm-more">
          <Button :loading="brandsQuery.isFetchingNextPage.value" @click="brandsQuery.fetchNextPage()">
            加载更多
          </Button>
        </div>
      </div>
    </template>

    <!--
      品牌表单：**新建与编辑共用一个弹窗**，字段顺序 / label 文案 / 必填星号 / 两列布局
      严格照原型 `renderBrandForm`（`SparkRise(2).html:1165-1180`）与 `.form-grid`
      （同文 `:132`，窄屏 `:304` 转单列）。
    -->
    <Dialog v-model:open="dialogOpen" :title="dialogTitle">
      <p v-if="editingBrand !== null" class="muted bm-dialog-note">
        正在编辑「{{ brandLabel(editingBrand) }}」
        <template v-if="saveTreeRevision !== null">
          · 库树版本 <code>{{ saveTreeRevision }}</code>
        </template>
        <template v-else> · 库树版本获取中（保存不带并发保护）</template>
      </p>
      <p v-else class="muted bm-dialog-note">
        保存时先建一个 <code>brand</code> 类型节点（挂在库根节点下），再写品牌档案；
        两步都成功才算新建完成。档案写失败时会明确提示，节点不会被静默留下。
        <template v-if="!libraryId">保存时会自动创建素材库，无需填写。</template>
      </p>

      <div class="form-grid">
        <div class="field" :class="{ 'is-invalid': fieldErrors.name }">
          <label for="bfName">品牌名称 <span class="req">*</span></label>
          <input
            id="bfName"
            v-model="form.name"
            maxlength="255"
            placeholder="例如：星野咖啡"
            data-autofocus
            :aria-invalid="fieldErrors.name ? 'true' : undefined"
            :aria-describedby="fieldErrors.name ? 'bfNameError' : undefined"
            @input="clearFieldError('name')"
          />
          <p v-if="fieldErrors.name" id="bfNameError" class="field-error">{{ fieldErrors.name }}</p>
        </div>
        <div class="field">
          <label for="bfSlogan">Slogan</label>
          <input id="bfSlogan" v-model="form.slogan" maxlength="512" />
        </div>
        <div class="field" :class="{ 'is-invalid': fieldErrors.tone }">
          <label for="bfTone">调性标签 <span class="req">*</span></label>
          <input
            id="bfTone"
            v-model="form.tone_tags"
            placeholder="例如：温柔 / 克制"
            :aria-invalid="fieldErrors.tone ? 'true' : undefined"
            :aria-describedby="fieldErrors.tone ? 'bfToneError' : undefined"
            @input="clearFieldError('tone')"
          />
          <p v-if="fieldErrors.tone" id="bfToneError" class="field-error">{{ fieldErrors.tone }}</p>
        </div>
        <div class="field" :class="{ 'is-invalid': fieldErrors.audience }">
          <label for="bfAudience">目标人群 <span class="req">*</span></label>
          <input
            id="bfAudience"
            v-model="form.target_audience"
            maxlength="512"
            placeholder="例如：25-35 岁通勤女性"
            :aria-invalid="fieldErrors.audience ? 'true' : undefined"
            :aria-describedby="fieldErrors.audience ? 'bfAudienceError' : undefined"
            @input="clearFieldError('audience')"
          />
          <p v-if="fieldErrors.audience" id="bfAudienceError" class="field-error">{{ fieldErrors.audience }}</p>
        </div>
        <!--
          原型 A 这里是**一个**输入框「禁用词（逗号分隔）」，后端把中英分两列存
          （中文子串匹配 / 英文词边界匹配，不能合并）。所以主 label 照原型写，
          输入拆两个并给分组说明——不新增原型没有的 label。
        -->
        <div class="field">
          <label>禁用词（逗号分隔）</label>
          <div class="bf-banned">
            <input id="bfBanned" v-model="form.banned_words_zh" placeholder="中文（子串匹配）" />
            <input
              id="bfBannedEn"
              v-model="form.banned_words_en"
              placeholder="English（word boundary）"
            />
          </div>
          <p class="bf-note">中文按子串匹配、英文按词边界匹配，后端分两组保存</p>
        </div>
        <div class="field">
          <label for="bfViews">产品图片视图</label>
          <select id="bfViews" v-model="form.product_views" :disabled="!productFieldsEnabled">
            <option value="3">3 视图</option>
            <option value="6">6 视图</option>
          </select>
        </div>
        <div class="field">
          <label for="bfPrice">产品价格 / 优惠信息</label>
          <input
            id="bfPrice"
            v-model="form.price_info"
            placeholder="例如：¥29.9 起 · 第二件半价"
            :disabled="!productFieldsEnabled"
          />
          <p v-if="priceHint" class="bf-note">{{ priceHint }}</p>
        </div>
        <div class="field">
          <label for="bfScene">消费场景</label>
          <input
            id="bfScene"
            v-model="form.scene"
            placeholder="例如：通勤 / 办公室"
            :disabled="!productFieldsEnabled"
          />
        </div>
      </div>

      <!--
        上面三个字段属 `asset_product_profile`（DDL `db/ddl-DB-02.sql:550`：
        product_views「从原brand字段移入」），只能挂项目节点。所以先让用户指定
        归属项目；品牌下没有项目就置灰并说明——不猜、也不写到品牌节点上。
      -->
      <div class="field" :class="{ 'is-invalid': fieldErrors.project }">
        <label for="bfProject">产品级字段归属项目</label>
        <select
          id="bfProject"
          :value="productNodeId ?? ''"
          :disabled="formProjectNodes.length === 0 || productLoading"
          @change="onProjectSelect"
        >
          <option v-if="formProjectNodes.length !== 1" value="">
            {{ formProjectNodes.length === 0 ? '该品牌下还没有项目' : '请选择项目' }}
          </option>
          <option v-for="node in formProjectNodes" :key="node.node_id" :value="node.node_id">
            {{ projectLabel(node) }}
          </option>
        </select>
        <p class="bf-note">
          <template v-if="formProjectNodes.length === 0">
            产品图片视图 / 价格 / 消费场景属产品级资料，需先在该品牌下创建项目后填写。
          </template>
          <template v-else-if="productLoadError !== null">{{ productLoadError }}</template>
          <template v-else>
            这三项会写到该项目的产品档案；价格只保存能识别出的金额，优惠描述不落库。
          </template>
        </p>
      </div>

      <!--
        下面这些字段后端有、原型没有。排在上面 8 个原型字段**之后**，
        不打断原型顺序。
      -->
      <div class="form-grid">
        <div class="field">
          <label for="bfColor">品牌配色</label>
          <input id="bfColor" v-model="form.brand_colors" placeholder="例如：#6C4CF6 #FF9A5B" />
          <div class="swatch-row">
            <span
              v-for="color in formSwatches"
              :key="color"
              class="swatch-dot"
              :style="{ background: color }"
              :title="color"
            />
            <span class="small muted">色卡预览</span>
          </div>
        </div>
        <div class="field">
          <label for="bfFont">字体规范</label>
          <input id="bfFont" v-model="form.font_spec" />
        </div>
        <div class="field">
          <label for="bfIndustry">行业</label>
          <input id="bfIndustry" v-model="form.industry" maxlength="128" />
        </div>
        <div class="field">
          <label for="bfChannels">投放渠道</label>
          <input id="bfChannels" v-model="form.auth_channels" placeholder="例如：小红书、抖音" />
        </div>
      </div>

      <p v-if="saveError" class="sr-field__error" role="alert">{{ saveError }}</p>
      <p v-if="Object.keys(fieldErrors).length > 0" class="field-note field-note--error">
        请检查标红的字段（带 * 的是必填项）
      </p>

      <div class="row bm-dialog-actions">
        <Button @click="dialogOpen = false">取消</Button>
        <Button
          variant="primary"
          :loading="saving"
          :disabled="writeBlocked"
          :disabled-reason="writeBlocked ? WRITE_BLOCKED_REASON : undefined"
          @click="save()"
        >
          保存
        </Button>
      </div>
    </Dialog>

    <!-- 挂到业务树里已有 brand 节点：只做节点选择，选中后落同一个品牌表单 -->
    <Dialog v-model:open="pickerOpen" title="选择品牌节点">
      <p class="muted bm-hint">
        只在「业务树里已有 brand 节点、但还没有档案」时用这条路。brand_id 就是节点 ID。
      </p>
      <States v-if="brandNodesQuery.isPending.value" kind="loading" title="加载业务树…" />
      <States
        v-else-if="brandNodesQuery.error.value instanceof ApiError"
        kind="error"
        :title="(brandNodesQuery.error.value as ApiError).message"
        :description="`原始标识 ${rawCodeOf(brandNodesQuery.error.value)}`"
        :trace-id="(brandNodesQuery.error.value as ApiError).traceId"
        retryable
        @retry="brandNodesQuery.refetch()"
      />
      <template v-else>
        <States
          v-if="candidates.length === 0"
          kind="empty"
          title="没有可挂档案的品牌节点"
          description="业务树里还没有 brand 类型节点，或它们都已有档案。可以改用「+ 新建品牌」。"
        />
        <ul v-else class="bm-candidates">
          <li v-for="node in candidates" :key="node.node_id">
            <button type="button" class="bm-candidate" @click="startCreate(node.node_id)">
              <span>{{ node.display_name || node.node_id }}</span>
              <code>{{ node.node_id }}</code>
            </button>
          </li>
        </ul>
        <p v-if="createError" class="sr-field__error" role="alert" :title="createErrorRaw ?? undefined">
          {{ createError }}
        </p>
        <div class="row bm-dialog-actions">
          <Button block @click="router.push('/assets')">去业务树建 brand 节点</Button>
          <Button @click="pickerOpen = false">取消</Button>
        </div>
      </template>
    </Dialog>

    <!-- 新建 / 编辑项目（原型 renderProjectForm，`SparkRise(2).html:1177-1182`） -->
    <Dialog v-model:open="projectOpen" :title="editingProject === null ? '新建项目' : '编辑项目'">
      <p class="muted bm-dialog-note">
        项目是品牌节点（<code>{{ projectParentId }}</code>）的子节点；素材按节点归属，进入素材库时按它过滤。
      </p>
      <label class="sr-field">
        <span class="sr-field__label">项目名称</span>
        <input id="project-name" v-model="projectName" class="sr-input" maxlength="255" data-autofocus />
      </label>
      <p v-if="projectError" class="sr-field__error" role="alert" :title="projectErrorRaw ?? undefined">
        {{ projectError }}
      </p>
      <div class="row bm-dialog-actions">
        <Button
          variant="primary"
          :loading="projectSaving"
          :disabled="writeBlocked"
          :disabled-reason="writeBlocked ? WRITE_BLOCKED_REASON : undefined"
          @click="saveProjectForm()"
        >
          {{ editingProject === null ? '创建项目' : '保存名称' }}
        </Button>
        <Button @click="projectOpen = false">取消</Button>
      </div>
    </Dialog>

    <!-- 标签入口：标签树面板在 /assets，这里先把「去哪」说清楚再跳 -->
    <Dialog v-model:open="tagHintOpen" title="项目标签">
      <p class="bm-dialog-note">
        该项目（<b>{{ tagHintNode ? projectLabel(tagHintNode) : '' }}</b>）的标签树在素材库页的右侧面板里管理。
        打开后已按本项目过滤，左侧「标签树」即可增删标签层级。
      </p>
      <div class="row bm-dialog-actions">
        <Button variant="primary" @click="goTagHint()">打开素材库（按本项目过滤）</Button>
        <Button @click="tagHintOpen = false">取消</Button>
      </div>
    </Dialog>

    <!-- 退役确认（AS-03）：必须带 expected_tree_revision -->
    <Dialog v-model:open="retireOpen" title="退役品牌">
      <p class="bm-dialog-note">
        退役会移除该品牌节点；有活跃引用时必须明确选择处置方式，服务端不会代替你决定。
      </p>
      <p class="muted bm-dialog-note">{{ retirePendingNote }}</p>
      <label class="sr-field">
        <span class="sr-field__label">引用处置</span>
        <select v-model="retireDisposition" class="sr-input">
          <option value="block">有引用则拒绝（block）</option>
          <option value="retire_references">连带退役引用（retire_references）</option>
        </select>
      </label>
      <p v-if="retireError" class="sr-field__error" role="alert">{{ retireError }}</p>
      <div class="row bm-dialog-actions">
        <Button
          variant="danger"
          :loading="retiring"
          :disabled="retireTreeRevision === null || writeBlocked"
          :disabled-reason="
            retireTreeRevision === null ? '取不到库树版本，无法安全退役' : WRITE_BLOCKED_REASON
          "
          @click="confirmRetire()"
        >
          确认退役
        </Button>
        <Button @click="retireOpen = false">取消</Button>
      </div>
    </Dialog>

    <!-- 删除项目（AS-34/AS-35）：先预览影响集，确认后原子执行 -->
    <Dialog v-model:open="deleteProjectOpen" title="删除项目">
      <p class="bm-dialog-note">
        删除会退役该项目节点及其全部后代；有素材/计划引用时会先展示影响集，由你确认。
      </p>
      <p v-if="deleteProjectLoading" class="muted">正在计算影响集…</p>
      <template v-else-if="deleteProjectPreview">
        <p class="muted">
          受影响节点 <b>{{ deleteProjectPreview.affected_node_ids.length }}</b> ·
          活跃引用 <b>{{ deleteProjectPreview.active_refs.length }}</b> ·
          阻断引用 <b>{{ deleteProjectPreview.blocking_refs.length }}</b>
        </p>
        <p v-if="deleteProjectPreview.executable" class="muted">没有阻断引用，可以安全删除。</p>
        <p v-else class="sr-field__error" role="alert">
          有 {{ deleteProjectPreview.blocking_refs.length }} 处活跃引用（素材/计划仍挂在上面），需先解绑后才能删除。
        </p>
      </template>
      <p v-if="deleteProjectError" class="sr-field__error" role="alert">{{ deleteProjectError }}</p>
      <div class="row bm-dialog-actions">
        <Button
          variant="danger"
          :loading="deleteProjectExecuting"
          :disabled="!deleteProjectPreview?.executable"
          @click="confirmDeleteProject()"
        >
          确认删除
        </Button>
        <Button @click="deleteProjectOpen = false">取消</Button>
      </div>
    </Dialog>
  </div>
</template>

<style scoped>
.field.is-invalid .sr-input,
.field.is-invalid input {
  border-color: var(--sr-color-danger, #d92d20);
}

.field-error {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--sr-color-danger, #d92d20);
}
</style>
