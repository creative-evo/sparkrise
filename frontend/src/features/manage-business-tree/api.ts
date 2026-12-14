/**
 * 业务树数据访问（AS-32 / AS-38）。
 *
 * 路径常量放在本 feature 内而不是 `app/providers/http.ts`：`http.ts` 的
 * `ENDPOINTS` 是 FE-01 的会话/上下文专用清单，本批次多个页面并行开发，
 * 往同一处挤会把合并冲突变成「谁改了常量」的扯皮。
 * 请求本身仍**只走** `app/providers/http` 的 `api`（CSRF/epoch/幂等都在那）。
 */

import { api } from '@/app/providers/http'
import type { BusinessContextView, BusinessNodeView, Page } from '@/shared/api/types'

const NODES = '/api/v1/asset/business-nodes'
const CONTEXT = '/api/v1/asset/business-context'

/** 单页上限（后端 `limit<=200`）。 */
const PAGE_LIMIT = 200
/** 兜底页数：防止后端游标异常时前端死循环。 */
const MAX_PAGES = 10

export interface NodePageQuery {
  libraryId?: string | null
  parentNodeId?: string | null
  cursor?: string | null
  limit?: number
  signal?: AbortSignal | undefined
}

export function listBusinessNodes(query: NodePageQuery): Promise<Page<BusinessNodeView>> {
  return api.get<Page<BusinessNodeView>>(NODES, {
    query: {
      library_id: query.libraryId ?? undefined,
      parent_node_id: query.parentNodeId ?? undefined,
      cursor: query.cursor ?? undefined,
      limit: query.limit ?? PAGE_LIMIT,
    },
    signal: query.signal,
  })
}

/**
 * 按游标拉完所有页，返回全库节点（`parent_node_id` 不传 = 列全库节点）。
 *
 * 为什么树要一次拉完而不是懒加载子节点：后端对「父为空」的查询返回的是
 * 全库节点且 `created_at DESC` 排序，逐层点开会让「还没点到的层级」
 * 在树上根本不存在，用户误以为节点丢了。游标仍严格按约定使用——
 * **原样回传、`next_cursor === null` 即止，不解析游标内容**。
 */
export async function listAllBusinessNodes(
  libraryId?: string | null,
  signal?: AbortSignal,
): Promise<BusinessNodeView[]> {
  const all: BusinessNodeView[] = []
  let cursor: string | null = null
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const result = await listBusinessNodes({ libraryId, cursor, signal })
    all.push(...result.items)
    if (result.next_cursor === null) {
      return all
    }
    cursor = result.next_cursor
  }
  return all
}

/** AS-38：取节点上下文。品牌页用它拿 `tree_revision`（写操作的 If-Match）。 */
export function getBusinessContext(
  nodeId: string,
  libraryId?: string | null,
): Promise<BusinessContextView> {
  return api.get<BusinessContextView>(CONTEXT, {
    query: { node_id: nodeId, library_id: libraryId ?? undefined },
  })
}
