/**
 * B11/B12 批量变体出片的请求封装（`66` §2 B11/B12）。
 *
 * 语义：一次提交多槽位候选组合，服务端挑出 N 条差异最大的变体；每条变体是
 * 一条普通剪辑（独立 edit_id），仍走各自的确认/采纳，不自动发布。
 */
import { api } from '@/app/providers/http'

const BATCHES_PATH = '/api/v1/production/edit-batches'

export interface CandidateClipIn {
  chunk_id?: string | null
  asset_uid?: string | null
  start_ts?: number | null
  end_ts?: number | null
}

export interface BatchSlot {
  name?: string | null
  query?: string | null
  max_candidates?: number
  candidates?: CandidateClipIn[] | null
  captions?: string[]
  duration_sec?: number | null
}

export interface CreateEditBatchRequest {
  brand_id: string
  slots: BatchSlot[]
  variant_count?: number
  audio_options?: unknown[]
  channel?: string | null
  seed?: number | null
  command_id?: string | null
}

export interface BatchVariant {
  index: number
  edit_id?: string | null
  request_id: string
  status?: string | null
  factors?: Record<string, unknown>
}

export interface EditBatchView {
  batch_id: string
  requested?: number | null
  generated: number
  shortfall_reason?: string | null
  pool_sizes?: Record<string, unknown> | null
  rejected_candidates?: Array<Record<string, unknown>>
  diversity?: Record<string, unknown> | null
  status_counts?: Record<string, number> | null
  variants: BatchVariant[]
}

/** B11：提交批量变体。 */
export function submitEditBatch(payload: CreateEditBatchRequest): Promise<EditBatchView> {
  return api.post<EditBatchView>(BATCHES_PATH, payload)
}

/** B12：查批量。 */
export function getEditBatch(batchId: string): Promise<EditBatchView> {
  return api.get<EditBatchView>(`${BATCHES_PATH}/${encodeURIComponent(batchId)}`)
}
