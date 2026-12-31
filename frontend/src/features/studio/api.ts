/**
 * B-studio 文生视频（BV `/ai/studio` 代理）请求封装。
 *
 * 语义：一句话选题 + 产品资料 + 包装图 → Seedance 文生视频。SR 只做代理
 * （品牌解析 + 包装图预签名在服务端完成），job 状态存 BV，前端轮询。
 */
import { api } from '@/app/providers/http'

const STUDIO_PATH = '/api/v1/production/studio-jobs'

export interface CreateStudioJobRequest {
  brand_id: string
  topic: string
  product_doc_text: string
  packshot_object_id: string
  duration_sec: 15 | 30 | 60
  resolution?: '720p' | '1080p'
  video_model?: 'seedance-2.6' | 'seedance-2.6-flash'
  max_video_tokens?: number
  command_id?: string | null
}

export interface StudioJobView {
  job_id: string
  brand_id?: string | null
  status?: string | null
  stage?: string | null
  progress?: number | null
  output?: Record<string, unknown> | null
  error_code?: string | null
  error_message?: string | null
}

/** B-studio 提交（202）。 */
export function submitStudioJob(payload: CreateStudioJobRequest): Promise<StudioJobView> {
  return api.post<StudioJobView>(STUDIO_PATH, payload)
}

/** B-studio 轮询。 */
export function getStudioJob(jobId: string): Promise<StudioJobView> {
  return api.get<StudioJobView>(`${STUDIO_PATH}/${encodeURIComponent(jobId)}`)
}
