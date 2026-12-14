/**
 * 业务树装配（纯函数，便于单测）。
 *
 * 后端 `AS-32` 在「不传 `parent_node_id`」时返回**全库节点**且按
 * `created_at DESC` 排；展示顺序由各节点自己的 `sort_order` 表达。
 * 所以前端只做两件事：按 `parent_node_id` 归位、按 `sort_order` 排同层。
 *
 * 孤立节点（父节点被软删或不在本页）**当根显示**：直接丢弃会让用户
 * 看到「树里少了一个节点」却没有任何解释。
 */

import type { BusinessNodeView } from '@/shared/api/types'

export interface TreeNode {
  node: BusinessNodeView
  depth: number
  hasChildren: boolean
}

/** 同层排序：`sort_order` 升序，再按名称，最后按 id 保证稳定。 */
function compareSiblings(a: BusinessNodeView, b: BusinessNodeView): number {
  if (a.sort_order !== b.sort_order) {
    return a.sort_order - b.sort_order
  }
  const an = a.display_name ?? ''
  const bn = b.display_name ?? ''
  if (an !== bn) {
    return an.localeCompare(bn, 'zh-Hans-CN')
  }
  return a.node_id.localeCompare(b.node_id)
}

export function buildTreeRows(
  nodes: readonly BusinessNodeView[],
  collapsed: ReadonlySet<string> = new Set(),
): TreeNode[] {
  const ids = new Set(nodes.map((node) => node.node_id))
  const childrenOf = new Map<string | null, BusinessNodeView[]>()

  for (const node of nodes) {
    // 父不在本次结果里 → 归到根，避免整棵子树消失
    const parent = node.parent_node_id !== null && ids.has(node.parent_node_id)
      ? node.parent_node_id
      : null
    const bucket = childrenOf.get(parent)
    if (bucket) {
      bucket.push(node)
    } else {
      childrenOf.set(parent, [node])
    }
  }

  const rows: TreeNode[] = []
  const walk = (parent: string | null, depth: number) => {
    const children = childrenOf.get(parent) ?? []
    for (const node of [...children].sort(compareSiblings)) {
      const hasChildren = (childrenOf.get(node.node_id)?.length ?? 0) > 0
      rows.push({ node, depth, hasChildren })
      if (hasChildren && !collapsed.has(node.node_id)) {
        walk(node.node_id, depth + 1)
      }
    }
  }
  walk(null, 0)
  return rows
}

/** 节点显示名：库根节点在 DDL 里 `display_name` 为 NULL，显示库名。 */
export function nodeLabel(node: BusinessNodeView, libraryName?: string | null): string {
  if (node.display_name) {
    return node.display_name
  }
  if (node.parent_node_id === null) {
    return libraryName || '库根节点'
  }
  return node.node_id
}
