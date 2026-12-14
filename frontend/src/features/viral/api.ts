/**
 * viral 模块（爆款）的请求封装。**路径只写在这一次**，页面不拼字符串。
 *
 * 全部走 `app/providers/http` 的 `api`（CSRF / epoch 守卫 / 401 回调都在那一层），
 * 这里只负责「路径 + `If-Match` + 幂等键」这三件与 viral 契约相关的事。
 *
 * ## 三条不让步的规矩（都来自后端实现，不是猜）
 *
 * 1. **`If-Match` 只在改动既有资源时给**：`VR-09` 软删要 `If-Match: <revision>`，
 *    缺了后端直接 428（`viral.py:_revision_header`）。新建动作（`VR-01`）不无中生有。
 * 2. **`VR-05` 的幂等键必须稳定**：后端没收到 `Idempotency-Key` 时退回
 *    `viral-handoff:{version_id}`，连点两次拿到同一个键、仓储唯一键拦住第二条。
 *    前端若每次生成随机键，等于把后端的幂等关掉——所以这里**按版本派生**同一个键。
 * 3. **`VR-05` 的 `quote` 只能是服务端下发的报价**：后端 `parse_handoff_quote`
 *    只认 `pricing_policy_id` + 正整数 `quoted_points`，点数不接受前端赋值。
 *
 * ## 视频为什么走对象存储直传
 *
 * `VR-01` 的 `import_type='object'` 要一个**已存在的对象**。爆款视频同理：
 * 前端先用 `upload-intents` → 直传 → `completion` 把字节放进对象存储，
 * 拿到 `object_id` 再登记素材。**不建素材主档**（不传 `businessNodeId`）：
 * 爆款原片是「参考素材」，不该在自有素材库里多一条可被当作品牌素材使用的资产。
 */

import { api } from '@/app/providers/http'
import { createAssetUploader } from '@/features/upload-asset/uploader'
import type {
  ImportViralItemRequest,
  PointsQuoteView,
  ViralConfirmationRequest,
  ViralHandoffAccepted,
  ViralHandoffRequest,
  ViralItemPage,
  ViralItemView,
  ViralRewriteAccepted,
  ViralRewriteRequest,
  ViralVersionPage,
  ViralVersionView,
} from '@/shared/api/types'

const BASE = '/api/v1/viral'
const QUOTE_PATH = '/api/v1/account/points-quotes'

/**
 * `VR-05` 的报价动作名（定价策略里必须有这一项，否则后端 503 `E0011`）。
 * 与后端 `tools/bootstrap/seed_points_policy.py: REQUIRED_ACTIONS` 一致。
 */
export const VIRAL_HANDOFF_ACTION = 'viral.production_handoff'

/** `VR-09` 软删回执（`viral.py: DeleteItemResponse`，`extra="forbid"`）。 */
export interface ViralDeleteAccepted {
  viral_id: string
  status: string
  deleted_at: string
  revision: number
}

/** 单页上限（后端 `limit<=200`）。 */
const PAGE_LIMIT = 200

function ifMatch(revision: number): Record<string, string> {
  return { 'If-Match': String(revision) }
}

/**
 * `VR-05` 的稳定幂等键。**不要**换成随机值：随机键 = 每次都是新意图。
 *
 * 与后端 `_idempotency_key` 的长度约束（16~128）对齐。
 */
export function handoffIdempotencyKey(versionId: string): string {
  return `viral-handoff:${versionId}`
}

// ---- VR-01 导入 -----------------------------------------------------------

/**
 * `VR-01` 登记一条爆款素材。
 *
 * **不开随机幂等键**：后端按 `source_hash` 去重（同一份来源重复导入返回原记录），
 * 而随机 `Idempotency-Key` 会让每次提交都被当成新意图，反而绕过去重。
 */
export function importViralItem(body: ImportViralItemRequest): Promise<ViralItemView> {
  return api.post<ViralItemView>(`${BASE}/viral-items`, body)
}

// ---- VR-06 / VR-02 读 -----------------------------------------------------

export function listViralItems(
  params: { cursor?: string | null; limit?: number },
  signal?: AbortSignal,
): Promise<ViralItemPage> {
  return api.get<ViralItemPage>(`${BASE}/viral-items`, {
    // `after_seq` 是**不透明游标**：原样回传 `next_cursor`，不解析不构造
    query: { after_seq: params.cursor ?? undefined, limit: params.limit ?? PAGE_LIMIT },
    signal,
  })
}

export function getViralItem(viralId: string, signal?: AbortSignal): Promise<ViralItemView> {
  return api.get<ViralItemView>(`${BASE}/viral-items/${encodeURIComponent(viralId)}`, { signal })
}

// ---- VR-03 改写 -----------------------------------------------------------

/** `VR-03`：202 只表示受理，版本由 viral worker 落库（当前环境 analyze 端口未注册）。 */
export function requestViralRewrite(
  viralId: string,
  body: ViralRewriteRequest,
  idempotencyKey: string,
): Promise<ViralRewriteAccepted> {
  return api.post<ViralRewriteAccepted>(
    `${BASE}/viral-items/${encodeURIComponent(viralId)}/rewrite-requests`,
    body,
    { idempotencyKey },
  )
}

// ---- VR-07 / VR-08 版本 ---------------------------------------------------

export function listViralVersions(
  viralId: string,
  params: { cursor?: number | null; limit?: number },
  signal?: AbortSignal,
): Promise<ViralVersionPage> {
  return api.get<ViralVersionPage>(`${BASE}/viral-items/${encodeURIComponent(viralId)}/versions`, {
    // 这里的游标是 `version_no`（整数），与素材列表的字符串游标不是一回事
    query: { after_seq: params.cursor ?? undefined, limit: params.limit ?? PAGE_LIMIT },
    signal,
  })
}

export function getViralVersion(versionId: string, signal?: AbortSignal): Promise<ViralVersionView> {
  return api.get<ViralVersionView>(`${BASE}/viral-versions/${encodeURIComponent(versionId)}`, {
    signal,
  })
}

// ---- VR-04 确认 -----------------------------------------------------------

/** `VR-04`：`version_hash` 必须是服务端可重算的文案指纹；合规必须显式 true。 */
export function confirmViralVersion(
  versionId: string,
  body: ViralConfirmationRequest,
): Promise<ViralVersionView> {
  return api.post<ViralVersionView>(
    `${BASE}/viral-versions/${encodeURIComponent(versionId)}/confirmations`,
    body,
  )
}

// ---- AC-12 报价 + VR-05 交接 ---------------------------------------------

/** `AC-12`：交接前的真实报价（点数只由服务端给）。 */
export function requestViralHandoffQuote(inputHash: string): Promise<PointsQuoteView> {
  return api.post<PointsQuoteView>(QUOTE_PATH, {
    action: VIRAL_HANDOFF_ACTION,
    input_hash: inputHash,
  })
}

/** `VR-05`：同一版本重复点击复用同一个幂等键，后端只建一个生产任务。 */
export function handoffViralVersion(
  versionId: string,
  body: ViralHandoffRequest,
): Promise<ViralHandoffAccepted> {
  return api.post<ViralHandoffAccepted>(
    `${BASE}/viral-versions/${encodeURIComponent(versionId)}/production-handoffs`,
    body,
    { idempotencyKey: handoffIdempotencyKey(versionId) },
  )
}

// ---- VR-09 软删 -----------------------------------------------------------

/** `VR-09`：软删（只落 `deleted_at` + `archived`，行保留供审计）。 */
export function deleteViralItem(viralId: string, revision: number): Promise<ViralDeleteAccepted> {
  return api.delete<ViralDeleteAccepted>(`${BASE}/viral-items/${encodeURIComponent(viralId)}`, {
    headers: ifMatch(revision),
  })
}

// ---- 爆款视频直传 ---------------------------------------------------------

/**
 * 把爆款视频放进对象存储，返回 `object_id` 供 `VR-01`（`import_type='object'`）引用。
 *
 * 大小/类型**先在前端判**（`validateUploadFile` 是后端白名单的副本），
 * 超过上限直接拒绝，不把大文件推给后端；但真正的授权判定仍在后端。
 */
export async function uploadViralVideo(
  file: File,
  signal?: AbortSignal,
): Promise<{ objectId: string; verifiedSource: string }> {
  const uploader = createAssetUploader({ api })
  // 不给 businessNodeId：爆款原片不建素材主档，只落到对象存储
  const result = await uploader.upload(file, { purpose: 'asset', signal })
  return {
    objectId: result.intent.object_id,
    verifiedSource: result.verifiedSource,
  }
}
