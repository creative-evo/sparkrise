/**
 * 品牌 / 项目的展示名。
 *
 * 为什么单独抽出来：顶栏（`GlobalBrandBar`）与 `/assets` 都要显示「当前品牌名」
 * 与「项目名」，两边各写一套兜底就会漂移成两个说法（用户已经报过一次
 * 「品牌名显示成 品牌 1 / 品牌 2」）。这里只做纯函数，不碰状态。
 *
 * `asset_brand_profile` 没有 name 列（`logo_rules` 实测是 `{}`），品牌真实名称在
 * 业务节点的 `display_name`，所以品牌名必须拿节点列表来解析。
 */
import type { BrandView, BusinessNodeView } from '@/shared/api/types'

/**
 * 品牌展示名。回落顺序：
 * 节点 `display_name` → `logo_rules.name` → `品牌 N`。
 */
export function brandLabel(
  brand: BrandView,
  index: number,
  nodes: readonly BusinessNodeView[],
): string {
  const nodeName = nodes.find((node) => node.node_id === brand.brand_id)?.display_name?.trim()
  if (nodeName) {
    return nodeName
  }
  const fallback = brand.logo_rules?.name
  return typeof fallback === 'string' && fallback !== '' ? fallback : `品牌 ${index + 1}`
}

/** 项目展示名：`display_name` 为空时给「项目 N」，不露 `nod_xxx`。 */
export function projectLabel(node: BusinessNodeView, index: number): string {
  return node.display_name && node.display_name !== '' ? node.display_name : `项目 ${index + 1}`
}
