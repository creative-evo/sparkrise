/**
 * 品牌数据访问（AS-01/02/03 + `/ai/brands` 写入口）。
 *
 * 写入只有一条路：`POST /api/v1/ai/brands`（后端 `ai_router`，
 * 绝对路径 `/api/v1/ai` 而不是 `/api/v1/asset`）。原因见后端注释：
 * 老前端已在调 `/ai/brands`，换前缀等于破坏兼容。
 */

import { api } from '@/app/providers/http'
import type {
  BrandRetirementAccepted,
  BrandRetirementRequest,
  BrandUpsertRequest,
  BrandView,
  BusinessNodeView,
  HierarchyChangeView,
  HierarchyPreviewView,
  Page,
  Revision,
} from '@/shared/api/types'
import { parseRevisionOrNull } from '@/shared/api/revision'

const BRANDS = '/api/v1/asset/brands'
const BRAND_WRITE = '/api/v1/ai/brands'
/** `AS-32`/`AS-33`：业务节点读写（与 `features/manage-business-tree/api.ts` 同路径）。 */
const NODES = '/api/v1/asset/business-nodes'

export interface BrandListQuery {
  libraryId?: string | null
  cursor?: string | null
  limit?: number
}

export function listBrands(query: BrandListQuery = {}): Promise<Page<BrandView>> {
  return api.get<Page<BrandView>>(BRANDS, {
    query: {
      library_id: query.libraryId ?? undefined,
      cursor: query.cursor ?? undefined,
      limit: query.limit ?? 50,
    },
  })
}

export function getBrand(brandId: string): Promise<BrandView> {
  return api.get<BrandView>(`${BRANDS}/${encodeURIComponent(brandId)}`)
}

/**
 * upsert 品牌档案。
 *
 * `ifMatchTreeRevision` 传的是**库的树版本**（后端 `if_match_optional`），
 * 不是品牌档案的 `revision`：改档案也会 bump 树版本，读端靠它判断
 * 「手里的品牌语义过没过期」。传了就能挡住并发覆盖，不传则跳过 CAS。
 *
 * `libraryId` 走 query（后端 `upsert_brand(library_id=Query)`，`resolve_library`
 * **显式优先**）：品牌页刚自动建出素材库、会话还没来得及切到它时，只有显式
 * 带上 `library_id` 才能把档案写进那个新库。不给就仍然按会话里的当前库走。
 */
export function upsertBrand(
  body: BrandUpsertRequest,
  ifMatchTreeRevision?: Revision | null,
  libraryId?: string | null,
): Promise<BrandView> {
  // 树版本只接受正十进制字符串（`>= 1`）；`0`/非法值视为「不带 If-Match」
  const ifMatch = parseRevisionOrNull(ifMatchTreeRevision)
  return api.post<BrandView>(BRAND_WRITE, body, {
    query: { library_id: libraryId ?? undefined },
    headers: ifMatch ? { 'If-Match': ifMatch } : {},
    // 同一个业务意图重试要复用键；这里交给客户端按次生成
    idempotencyKey: true,
  })
}

/**
 * `AS-32` POST `/asset/business-nodes`：建节点。
 *
 * 请求体字段名**照后端 `BusinessNodeCreateRequest` 原文**
 * （`hierarchy.py:200-210`，`extra="forbid"`，拼错一个字段就 422）：
 * `node_type_code` / `display_name` / `parent_node_id` / `profile_kind` /
 * `expected_tree_revision` / `command_id`。
 *
 * 两个不能省的点：
 * - `expected_tree_revision` 是**必填非空**（`ge=1`），不是可选并发保护。
 *   传错值后端直接 409「树版本已变化，请刷新后重试」，不会兜底。
 * - `parent_node_id` 不能为空：`asset_business_node.root_slot` 是生成列，
 *   每库只允许一个 `parent_node_id IS NULL` 的节点（库根），
 *   不带父级建第二个根会撞唯一键。
 *
 * 幂等键走 `Idempotency-Key` 头（`shared.py: idempotency_key` 头优先）。
 */
export interface BusinessNodeCreateBody {
  node_type_code: string
  display_name: string | null
  parent_node_id: string | null
  expected_tree_revision: Revision
}

export function createBusinessNode(
  body: BusinessNodeCreateBody,
  libraryId?: string | null,
): Promise<BusinessNodeView> {
  return api.post<BusinessNodeView>(NODES, body, {
    query: { library_id: libraryId ?? undefined },
    idempotencyKey: true,
  })
}

/** `AS-33` PATCH：后端只接受 `display_name` / `sort_order`（`extra="forbid"`）。 */
export interface BusinessNodePatchBody {
  display_name?: string
  sort_order?: number
}

/**
 * `AS-33` PATCH `/asset/business-nodes/{node_id}`：改名 / 改排序。
 *
 * `If-Match` **必带**（`shared.py: if_match_revision`，缺了直接 428）——
 * 承载的是**节点自己的行 `revision`**（不是库 `tree_revision`）。
 * `parent_node_id` / `node_type_code` 进不来：结构变更要走 `AS-34`/`AS-35`。
 */
export function patchBusinessNode(
  nodeId: string,
  body: BusinessNodePatchBody,
  options: { libraryId?: string | null; revision: Revision },
): Promise<BusinessNodeView> {
  return api.patch<BusinessNodeView>(`${NODES}/${encodeURIComponent(nodeId)}`, body, {
    query: { library_id: options.libraryId ?? undefined },
    headers: { 'If-Match': options.revision },
  })
}

export function requestBrandRetirement(
  brandId: string,
  body: BrandRetirementRequest,
): Promise<BrandRetirementAccepted> {
  return api.post<BrandRetirementAccepted>(
    `${BRANDS}/${encodeURIComponent(brandId)}/retirement-requests`,
    body,
    { idempotencyKey: true },
  )
}

// ---------------------------------------------------------------------------
// `AS-34`/`AS-35`：结构变更预览 + 原子执行（项目删除走这里）
// ---------------------------------------------------------------------------

const PREVIEWS = '/api/v1/asset/hierarchy-change-previews'
const CHANGES = '/api/v1/asset/hierarchy-changes'

/** `AS-34` 预览请求体（target 走 `target_id`，删项目 = `retire_node`）。 */
export interface HierarchyPreviewBody {
  operation: 'retire_node' | 'move_node' | 'restore_node' | 'activate_schema'
  target_id?: string | null
  payload?: Record<string, unknown>
  expected_tree_revision: Revision
  command_id?: string | null
}

export function createHierarchyChangePreview(
  body: HierarchyPreviewBody,
  libraryId?: string | null,
): Promise<HierarchyPreviewView> {
  return api.post<HierarchyPreviewView>(PREVIEWS, body, {
    query: { library_id: libraryId ?? undefined },
  })
}

/** `AS-35` 执行请求体（operation/target 由 preview_token 携带，可重报须一致）。 */
export interface HierarchyChangeBody {
  preview_token: string
  expected_tree_revision: Revision
  operation?: string
  payload?: Record<string, unknown>
  command_id?: string | null
}

export function createHierarchyChange(
  body: HierarchyChangeBody,
  libraryId?: string | null,
): Promise<HierarchyChangeView> {
  return api.post<HierarchyChangeView>(CHANGES, body, {
    query: { library_id: libraryId ?? undefined },
    idempotencyKey: true,
  })
}

// ---------------------------------------------------------------------------
// `AS-37` 业务资料（按节点寻址）
//
// 产品级资料（图片视图 / 价格 / 消费场景）在 `asset_product_profile` 里，
// 主键是 `node_id`——它不是品牌档案的字段（DDL `db/ddl-DB-02.sql:550`
// 原文：product_views「从原brand字段移入」）。所以只能按项目节点读写。
// ---------------------------------------------------------------------------

/** `AS-37` GET/PATCH 的返回壳；`fields` 是该资料类型的整行业务字段。 */
export interface NodeProfileView {
  node_id: string
  profile_kind: 'company' | 'brand' | 'product'
  fields: Record<string, unknown>
  revision: Revision
}

export type ProfileKind = NodeProfileView['profile_kind']

/** `AS-37` GET：该节点尚无档案时后端返回 404（是空态，不是错误）。 */
export function getNodeProfile(nodeId: string, profileKind: ProfileKind): Promise<NodeProfileView> {
  return api.get<NodeProfileView>(`${NODES}/${encodeURIComponent(nodeId)}/profile`, {
    query: { profile_kind: profileKind },
  })
}

/**
 * `AS-37` PATCH：upsert 该节点的资料。
 *
 * ## `If-Match` 传的是**档案行**的 `revision`，不是节点行的
 *
 * 它必带（缺了 428）而且**会校验值**（后端 `2b5f849` 起是真乐观锁，失配 409
 * `E0009`「业务资料已变化，请刷新后重试」）。比对对象是
 * `asset_brand_profile` / `asset_company_profile` / `asset_product_profile`
 * 里那一行的 `revision`——和 `asset_business_node.revision` 是两套独立的版本号，
 * 传节点行的值必 409。
 *
 * **档案行还不存在时只能传 `0`**（后端明确：首写用 `If-Match: 0`，
 * 传非 0 会被当成「我以为在改一个不存在的版本」而 409）。
 *
 * 所以调用方必须先 `GET .../profile` 拿到真实 revision：有档案用它的，
 * 404 空态用 0；写完把响应里的新 revision 回写，否则第二次保存又 409。
 */
export function patchNodeProfile(
  nodeId: string,
  body: { profile_kind: ProfileKind; fields: Record<string, unknown> },
  options: { libraryId?: string | null; revision: Revision },
): Promise<NodeProfileView> {
  return api.patch<NodeProfileView>(`${NODES}/${encodeURIComponent(nodeId)}/profile`, body, {
    query: { library_id: options.libraryId ?? undefined },
    headers: { 'If-Match': options.revision },
  })
}
