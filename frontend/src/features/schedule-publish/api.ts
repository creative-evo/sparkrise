/**
 * 发布 / 查单 / 转导出 / 候选文案的请求封装（`03` DS-03~DS-08）。
 *
 * 只有一个原则要在这里守住：**202 不是 200**。四个写接口全返回 202，
 * 代表「已受理」而不是「已完成」；本文件只如实回传响应，不加工成成功。
 */

import { api } from '@/app/providers/http'
import type {
  CaptionRequest,
  CaptionView,
  ManualExportRequest,
  ManualExportStatusView,
  ManualExportView,
  PublishBatchRequest,
  PublishTaskListResponse,
  ReconciliationRequest,
  ReconciliationView,
  RunAcceptedSet,
} from '@/shared/api/types'

export const PUBLISH_TASKS_PATH = '/api/v1/distribution/publish-tasks'
export const CAPTION_PATH = '/api/v1/distribution/caption-generation-requests'

/**
 * DS-03：建发布任务。
 *
 * `idempotencyKey` 由调用方持有并复用（一次外发意图一个键）。这里不接受
 * `true`（自动生成）——每次重试换键就会建出第二条任务，而平台侧删不掉。
 */
export function createPublishTasks(
  body: PublishBatchRequest,
  idempotencyKey: string,
): Promise<RunAcceptedSet> {
  // 202 = 逐目标受理（RunAcceptedSet），不是已发布结论；整批全幂等重放为 200。
  return api.post<RunAcceptedSet>(PUBLISH_TASKS_PATH, body, { idempotencyKey })
}

/** DS-04：按批次/平台/游标查子任务（返回聚合的 summary）。 */
export function listPublishTasks(
  params: { batchId?: string; platform?: string; cursor?: string | null; limit?: number },
  signal?: AbortSignal,
): Promise<PublishTaskListResponse> {
  return api.get<PublishTaskListResponse>(PUBLISH_TASKS_PATH, {
    query: {
      batch_id: params.batchId || undefined,
      platform: params.platform || undefined,
      cursor: params.cursor ?? undefined,
      limit: params.limit ?? 50,
    },
    signal,
  })
}

/** DS-05：`unknown` 的对账请求——只查平台，不重发。 */
export function requestReconciliation(
  publishId: string,
  body: ReconciliationRequest,
  idempotencyKey: string,
): Promise<ReconciliationView> {
  return api.post<ReconciliationView>(
    `${PUBLISH_TASKS_PATH}/${publishId}/reconciliation-requests`,
    body,
    { idempotencyKey },
  )
}

/** DS-06：转手动导出（导出 ≠ 平台已发布）。 */
export function requestManualExport(
  publishId: string,
  body: ManualExportRequest,
  idempotencyKey: string,
): Promise<ManualExportView> {
  return api.post<ManualExportView>(
    `${PUBLISH_TASKS_PATH}/${publishId}/manual-export-requests`,
    body,
    { idempotencyKey },
  )
}

/**
 * DS-06 落地：查导出记录状态与下载地址。
 *
 * 只有 `completed` 才给 `download_url`（签名短时效）；`pending` 是「导出中」，
 * `failed` 是「失败」。调用方按状态轮询，不要用一次 GET 的 `pending` 当终态。
 */
export function getManualExportStatus(
  publishId: string,
  recordId: string,
  signal?: AbortSignal,
): Promise<ManualExportStatusView> {
  return api.get<ManualExportStatusView>(
    `${PUBLISH_TASKS_PATH}/${publishId}/manual-export-requests/${recordId}`,
    { signal },
  )
}

/** DS-08：申请候选文案（只读候选，确认前不外发）。 */
export function requestCaptionCandidates(
  body: CaptionRequest,
  idempotencyKey: string,
): Promise<CaptionView> {
  return api.post<CaptionView>(CAPTION_PATH, body, { idempotencyKey })
}
