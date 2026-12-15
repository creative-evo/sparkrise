/**
 * 顶栏「当前品牌 › 项目 · N 素材」的数据装配（只读）。
 *
 * 三个不可让步的点：
 *
 * 1. **不新增接口**：品牌走 `GET /api/v1/asset/brands`，项目与素材数走
 *    `GET /api/v1/asset/business-nodes`（`listAllBusinessNodes`）。
 *    `asset_count` 就是该节点子树未删除素材数（库根 = 全库、品牌 = 品牌子树、
 *    项目 = 该项目），不需要额外的计数接口。
 * 2. **queryKey 与 `/assets` 逐字一致**（`scopedQueryKey(context.scopeKey, 'asset',
 *    'brands' | 'business-nodes', libraryId)`，注意**后面不再追加任何分段**——
 *    `BrandsPage` 用的是 `'brands','list'`、`HomePage` 是 `'brands','home'`，
 *    它们本来就不共享缓存，别照抄那两处）：同一个缓存在两处复用，页面在看的
 *    时候顶栏不会再发一次请求，也不会出现「顶栏 3 条、列表 5 条」。
 *    `queryFn` 也一样（带 `signal`、`limit: 50`、无 `cursor`），谁先挂载结果都相同。
 * 3. **能力与范围双闸门**：没有 `brand_profile` 不发品牌请求（否则 403 被读成
 *    「没有品牌」），没有 `library_id` 一律不发（后端会 400）。
 *
 * 这里只读不写：`selectedBrandId` / `selectedProjectId` 由 `useBrandProjectStore`
 * 持有，本文件只按「找不到就回落到第一个品牌」做展示（与 `/assets` 的回落一致）。
 */
import { computed, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { useContextStore } from '@/app/providers/context'
import { api } from '@/app/providers/http'
import { scopedQueryKey } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { listAllBusinessNodes } from '@/features/manage-business-tree/api'
import { CAPABILITY } from '@/shared/api/types'
import type { BrandView, BusinessNodeView, Page } from '@/shared/api/types'

import { brandLabel, projectLabel } from './labels'
import { useBrandProjectStore } from './store'

/** 顶栏品牌块的呈现状态（穷举，避免出现「空白但不说原因」）。 */
export type BrandBarState =
  /** 会话里没有 `library_id`：没有库就谈不上品牌 / 项目，给去素材库页的入口。 */
  | 'no-library'
  /** 品牌列表还没回来。 */
  | 'loading'
  /** 没有品牌档案能力，或读取失败：不编造「暂无品牌」。 */
  | 'no-access'
  /** 有库、有能力，但库里确实一个品牌都没有。 */
  | 'no-brand'
  /** 正常：有品牌（项目可空 = 全部项目）。 */
  | 'ready'

export function useBrandProjectData() {
  const session = useSessionStore()
  const context = useContextStore()
  const store = useBrandProjectStore()

  const canBrand = computed(() => session.hasCapability(CAPABILITY.BRAND_PROFILE))
  const canManage = computed(() => session.hasCapability(CAPABILITY.ASSET_MANAGE))
  const hasLibrary = computed(() => Boolean(session.libraryId))
  const scopeReady = computed(() => session.authenticated && hasLibrary.value)

  // 换库作废旧选择（幂等；`/assets` 也绑一次，谁先挂载都一样）
  watch(() => session.libraryId, (libraryId) => store.bindLibrary(libraryId), {
    immediate: true,
  })

  /**
   * queryKey 与 queryFn **必须与 `AssetsPage.vue:398` 那一条逐字一致**：
   * key 少一段/多一段就是另一个缓存槽（顶栏与页面各发一次请求，还会各说各话）。
   */
  const brandsQuery = useQuery<Page<BrandView>>({
    queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'brands', session.libraryId)),
    queryFn: ({ signal }) =>
      api.get<Page<BrandView>>('/api/v1/asset/brands', {
        query: { library_id: session.libraryId, limit: 50 },
        signal,
      }),
    enabled: computed(() => scopeReady.value && canBrand.value),
  })

  const nodesQuery = useQuery<BusinessNodeView[]>({
    queryKey: computed(() =>
      scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', session.libraryId ?? '-'),
    ),
    queryFn: ({ signal }) => listAllBusinessNodes(session.libraryId, signal),
    enabled: computed(() => scopeReady.value && canManage.value),
  })

  const brands = computed<BrandView[]>(() => brandsQuery.data.value?.items ?? [])
  const nodes = computed<BusinessNodeView[]>(() => nodesQuery.data.value ?? [])

  /** 当前品牌：store 里选中的那个；它不在当前库里时回落到第一个（与 `/assets` 一致）。 */
  const currentBrand = computed<BrandView | null>(() => {
    const list = brands.value
    if (list.length === 0) {
      return null
    }
    return list.find((brand) => brand.brand_id === store.selectedBrandId) ?? list[0] ?? null
  })

  const currentBrandIndex = computed(() => {
    const brand = currentBrand.value
    return brand ? brands.value.findIndex((item) => item.brand_id === brand.brand_id) : -1
  })

  const state = computed<BrandBarState>(() => {
    if (!hasLibrary.value) {
      return 'no-library'
    }
    if (!canBrand.value || brandsQuery.isError.value) {
      return 'no-access'
    }
    if (!brandsQuery.isSuccess.value) {
      return 'loading'
    }
    return brands.value.length === 0 ? 'no-brand' : 'ready'
  })

  /** 品牌名：`ready` 才有真名，其余状态给明确说法（**不许留空**，也不许写假名）。 */
  const brandName = computed<string>(() => {
    switch (state.value) {
      case 'no-library':
        return '未选择素材库'
      case 'no-brand':
        return '暂无品牌'
      case 'ready': {
        const brand = currentBrand.value
        return brand ? brandLabel(brand, currentBrandIndex.value, nodes.value) : '暂无品牌'
      }
      default:
        return '—'
    }
  })

  /** 品牌首字方块：只有拿到真名才渲染（「—」「暂无品牌」不该有个方块）。 */
  const brandInitial = computed<string>(() => {
    if (state.value !== 'ready') {
      return ''
    }
    return brandName.value.trim().slice(0, 1)
  })

  /** 当前项目节点：必须是 `project`，且确实在当前库的节点里。 */
  const currentProject = computed<BusinessNodeView | null>(() => {
    const id = store.selectedProjectId
    if (!id) {
      return null
    }
    const node = nodes.value.find((item) => item.node_id === id)
    return node && node.node_type_code === 'project' ? node : null
  })

  const projectName = computed<string>(() => {
    const project = currentProject.value
    if (!project) {
      return '全部项目'
    }
    const index = nodes.value
      .filter((item) => item.node_type_code === 'project' && item.parent_node_id === project.parent_node_id)
      .findIndex((item) => item.node_id === project.node_id)
    return projectLabel(project, index < 0 ? 0 : index)
  })

  /**
   * 素材数：选到项目用项目的 `asset_count`；没选项目用**品牌节点**的（= 该品牌
   * 子树，等价于该品牌下全部项目）；连品牌都没有的「全部项目」用库根的（全库）。
   * 节点还没读到就返回 `null` —— 调用方**省略**这一段，而不是显示 0。
   */
  const assetCount = computed<number | null>(() => {
    if (state.value !== 'ready' || !nodesQuery.isSuccess.value) {
      return null
    }
    const project = currentProject.value
    if (project) {
      return project.asset_count
    }
    const brand = currentBrand.value
    const brandNode = brand ? nodes.value.find((node) => node.node_id === brand.brand_id) : undefined
    if (brandNode) {
      return brandNode.asset_count
    }
    const roots = nodes.value.filter((node) => node.parent_node_id === null)
    const libraryRoot =
      roots.find((node) => node.node_type_code === 'library_root') ??
      (roots.length === 1 ? roots[0] : undefined)
    return libraryRoot ? libraryRoot.asset_count : null
  })

  return {
    state,
    brandName,
    brandInitial,
    projectName,
    assetCount,
    brands,
    nodes,
    currentBrand,
    currentProject,
  }
}
