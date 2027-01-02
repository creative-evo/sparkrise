/**
 * B-briefs 脚本规划（SR 代理 BV `/ai/briefs/plan`）请求封装。
 *
 * 一句话需求 → 多候选脚本 + 审批卡。plan 状态存 BV，SR 不落库（纯代理）。
 */
import { api } from '@/app/providers/http'

const BRIEF_PLANS_PATH = '/api/v1/production/brief-plans'

export interface CreateBriefPlanRequest {
  brand_id: string
  brief: string
  n?: number
  platform?: string | null
  duration_sec?: number | null
  asset_uids?: string[] | null
  command_id?: string | null
}

export interface BriefPlanCandidate {
  id?: string
  title?: string
  text?: string
  angle?: string
  verdict?: string
  score?: number
  failed?: boolean
  [key: string]: unknown
}

/** 对齐 SR `BriefPlanView`（BV `PlanOut` 透传）。 */
export interface BriefPlanView {
  plan_id: string
  brand_id?: string | null
  request_id?: string | null
  status?: string | null
  card?: Record<string, unknown> | null
  candidates?: BriefPlanCandidate[]
  error_code?: string | null
  error_message?: string | null
  retryable?: boolean | null
  created_at?: string | null
  updated_at?: string | null
}

/** B-briefs 提交（202）。 */
export function submitBriefPlan(payload: CreateBriefPlanRequest): Promise<BriefPlanView> {
  return api.post<BriefPlanView>(BRIEF_PLANS_PATH, payload)
}

/** B-briefs 轮询。 */
export function getBriefPlan(planId: string, signal?: AbortSignal): Promise<BriefPlanView> {
  return api.get<BriefPlanView>(`${BRIEF_PLANS_PATH}/${encodeURIComponent(planId)}`, { signal })
}
