/**
 * B-studio 文生视频（BV `/ai/studio` 代理）请求封装。
 *
 * 语义：一句话选题 + 产品资料 + 包装图 → Seedance 文生视频。SR 只做代理
 * （品牌解析 + 包装图预签名在服务端完成），job 状态存 BV，前端轮询。
 * 产物（成片/关键帧/字幕）走二进制 GET，错误仍是统一 JSON 信封。
 */
import { api } from '@/app/providers/http'

const STUDIO_PATH = '/api/v1/production/studio-jobs'

/** BV 人工门禁可停在的阶段（`stop_after`）。 */
export type StudioStopAfter = 'facts' | 'refs' | 'script' | 'keyframes' | 'video'

export interface CreateStudioJobRequest {
  brand_id: string
  topic: string
  product_doc_text: string
  packshot_object_id: string
  duration_sec: 15 | 30 | 60
  resolution?: '720p' | '1080p'
  video_model?: 'seedance-2.6' | 'seedance-2.6-flash'
  max_video_tokens?: number
  stop_after?: StudioStopAfter | null
  ref_object_ids?: string[]
  packshot_rotate?: 0 | 90 | 180 | 270
  extra?: string
  command_id?: string | null
}

export interface ResumeStudioJobRequest {
  stop_after?: StudioStopAfter | null
  max_video_tokens?: number | null
}

/** 对齐 SR `StudioJobView`（BV `StudioOut` 透传）。 */
export interface StudioJobView {
  job_id: string
  brand_id?: string | null
  request_id?: string | null
  status?: string | null
  stage?: string | null
  progress?: number | null
  duration_sec?: number | null
  resolution?: string | null
  video_model?: string | null
  video_model_id?: string | null
  max_video_tokens?: number | null
  estimated_video_tokens?: number | null
  spent_video_tokens?: number | null
  script_duration_sec?: number | null
  needs_human?: string | null
  script_problems?: string[] | null
  qa?: Record<string, unknown> | null
  manifest?: Record<string, unknown> | null
  output?: Record<string, unknown> | null
  error_code?: string | null
  error_message?: string | null
  retryable?: boolean | null
  created_at?: string | null
  updated_at?: string | null
}

/** B-studio 提交（202）。 */
export function submitStudioJob(payload: CreateStudioJobRequest): Promise<StudioJobView> {
  return api.post<StudioJobView>(STUDIO_PATH, payload)
}

/** B-studio 轮询。 */
export function getStudioJob(jobId: string, signal?: AbortSignal): Promise<StudioJobView> {
  return api.get<StudioJobView>(`${STUDIO_PATH}/${encodeURIComponent(jobId)}`, { signal })
}

/** 门禁确认后继续 / 调高预算（仅 `needs_human` / `failed` 可用）。 */
export function resumeStudioJob(jobId: string, payload: ResumeStudioJobRequest = {}): Promise<StudioJobView> {
  return api.post<StudioJobView>(`${STUDIO_PATH}/${encodeURIComponent(jobId)}/resume`, payload)
}

/** 下载关键帧拼图 jpg（门禁时给人看）。 */
export function downloadStudioKeyframes(jobId: string, signal?: AbortSignal): Promise<Blob> {
  return api.getBlob(`${STUDIO_PATH}/${encodeURIComponent(jobId)}/keyframes`, { signal })
}

/** 下载成片 mp4（未完成时后端按信封报错，不是空文件）。 */
export function downloadStudioVideo(jobId: string, signal?: AbortSignal): Promise<Blob> {
  return api.getBlob(`${STUDIO_PATH}/${encodeURIComponent(jobId)}/video`, { signal })
}

/** 下载字幕 srt（无字幕时后端 404）。 */
export function downloadStudioSubtitles(jobId: string, signal?: AbortSignal): Promise<Blob> {
  return api.getBlob(`${STUDIO_PATH}/${encodeURIComponent(jobId)}/subtitles`, { signal })
}
