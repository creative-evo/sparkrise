/**
 * 素材库数据访问（AS-04 / AS-05）。
 *
 * 读：`Page{items, next_cursor}`，游标不透明，前端只原样回传。
 * 写：建库（同事务建根节点，返回 `root_node_id`）、改说明/停用（`If-Match` 必带）。
 */

import { api } from '@/app/providers/http'
import type {
  LibraryCreateRequest,
  LibraryCreatedView,
  LibraryPatchRequest,
  LibraryView,
  Page,
  Revision,
} from '@/shared/api/types'

const LIBRARIES = '/api/v1/asset/libraries'

export function listLibraries(params: { cursor?: string | null; limit?: number } = {}) {
  return api.get<Page<LibraryView>>(LIBRARIES, {
    query: { cursor: params.cursor ?? undefined, limit: params.limit ?? 50 },
  })
}

export function createLibrary(body: LibraryCreateRequest): Promise<LibraryCreatedView> {
  return api.post<LibraryCreatedView>(LIBRARIES, body, { idempotencyKey: true })
}

/**
 * 改库的说明/状态。`revision` 走 `If-Match`：没有它就无法区分
 * 「我看到的状态」与「当前状态」，两个管理员会互相覆盖（`31` §15）。
 */
export function patchLibrary(
  libraryId: string,
  body: LibraryPatchRequest,
  revision: Revision,
): Promise<LibraryView> {
  return api.patch<LibraryView>(`${LIBRARIES}/${encodeURIComponent(libraryId)}`, body, {
    headers: { 'If-Match': revision },
    idempotencyKey: true,
  })
}
