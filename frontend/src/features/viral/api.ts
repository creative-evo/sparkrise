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
 * ## 202 受理没有 `viral_id`（`31:155` / §27）
 *
 * `VR-01` 成功返回**严格 `RunAccepted`**（202）：`viral` 与分析 run 同事务建出，
 * 但首响应不给资源 ID。要跟踪结果只能读 `status_url`（`GET /api/v1/viral/runs/{run_id}`）
 * 到终态后刷新 `VR-06` 列表定位素材——**不能**把首响应缺 `viral_id` 当失败。
 *
 * ## 视频为什么走对象存储直传
 *
 * `VR-01` 的 `import_type='file'` 要一个**已存在的对象**（`source_object_id`，
 * 后端内部映射为 `object` 语义）。爆款视频同理：
 * 前端先用 `upload-intents` → 直传 → `completion` 把字节放进对象存储，
 * 拿到 `object_id` 再登记素材。**不建素材主档**（不传 `businessNodeId`）：
 * 爆款原片是「参考素材」，不该在自有素材库里多一条可被当作品牌素材使用的资产。
 */

import { api } from '@/app/providers/http'
import { createAssetUploader } from '@/features/upload-asset/uploader'
import type {
  ImportViralItemRequest,
  PointsQuoteView,
  Revision,
  RunSnapshot,
  ViralConfirmationRequest,
  ViralHandoffAccepted,
  ViralHandoffRequest,
  ViralItemPage,
  ViralItemView,
  ViralRewriteAccepted,
  ViralRewriteRequest,
  ViralRunAccepted,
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
  revision: Revision
}

/** 单页上限（后端 `limit<=200`）。 */
const PAGE_LIMIT = 200

function ifMatch(revision: Revision): Record<string, string> {
  return { 'If-Match': revision }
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
 * `VR-01` 受理一条爆款素材导入，返回 202 严格 `RunAccepted`（**无 `viral_id`**）。
 *
 * `Idempotency-Key` 由调用方按「来源指纹」派生并复用于同一意图的重试；
 * 随机键会让重复点击变成新意图（后端虽仍按 `source_hash` 回原受理，但键要稳定）。
 */
export function importViralItem(
  body: ImportViralItemRequest,
  idempotencyKey: string,
): Promise<ViralRunAccepted> {
  return api.post<ViralRunAccepted>(`${BASE}/viral-items`, body, { idempotencyKey })
}

/**
 * `VR-01` 分析 run 的观测快照（`03` §11）。优先用受理回执给的 `status_url`。
 *
 * 只回答「跑到哪了」；拆解结果（`structure`）回 `VR-06`/`VR-02` 读。
 */
export function getViralRun(
  runId: string,
  statusUrl?: string | null,
  signal?: AbortSignal,
): Promise<RunSnapshot> {
  const path = statusUrl && statusUrl.length > 0 ? statusUrl : `${BASE}/runs/${runId}`
  return api.get<RunSnapshot>(path, { signal })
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
export function deleteViralItem(viralId: string, revision: Revision): Promise<ViralDeleteAccepted> {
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
