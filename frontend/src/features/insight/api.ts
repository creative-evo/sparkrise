/**
 * insight 模块的请求封装（`IN-01` ~ `IN-06`）。**路径只写在这一处**。
 *
 * 全部走 `app/providers/http` 的 `api`（CSRF / epoch 守卫 / 401 回调都在那一层），
 * 这里只负责「路径 + 幂等键 + 202 的 run 引用」三件与 insight 契约相关的事。
 *
 * ## 为什么这里有本地的「带 run 引用」类型
 *
 * `03` §11 要求 202 响应带 `{owner_service,run_id,status_url,events_url}`。
 * `shared/api/types.ts` 里的 `MetricImportView` / `MetricSyncView` /
 * `InsightReportCreatedView` 只列了业务字段，所以这里用交叉类型补上，
 * **并全部标成可选**：后端还没补这几个字段时（旧版本部署），页面照样能跑，
 * 只是读不到 run 的 `error_code`——此时页面会如实写「无法读取失败原因」，
 * 而不是假装「已受理」等于成功。
 */

import { api } from '@/app/providers/http'
import { REPORT_TYPE } from '@/shared/api/types'
import type {
  InsightReportCreatedView,
  InsightReportRequest,
  InsightReportView,
  MarketQuote,
  MetricImportView,
  MetricObservationList,
  MetricObservationView,
  MetricSyncRequest,
  MetricSyncView,
  RunSnapshot,
} from '@/shared/api/types'
import { OBSERVATION_AGE_VALUES } from './metrics'

const BASE = '/api/v1/insight'

/** `03` §11 的 run 引用（可能缺省，见文件头）。 */
export interface InsightRunRefs {
  owner_service?: string | null
  run_id?: string | null
  status_url?: string | null
  events_url?: string | null
}

export type MetricImportAccepted = MetricImportView & InsightRunRefs
export type MetricSyncAccepted = MetricSyncView & InsightRunRefs
export type ReportAccepted = InsightReportCreatedView & InsightRunRefs

/** `IN-04` 的查询参数（后端没有游标，`limit` 上界 200）。 */
export interface ObservationQuery {
  contentId?: string
  platform?: string
  dateFrom?: string
  dateTo?: string
  caliberVersion?: string
  limit?: number
}

/**
 * `IN-04`：确定性计数 + 金额 + 币种。
 *
 * **金额是十进制字符串**（后端 `str`），前端不做浮点比较；
 * 比率的分母为 0 时后端给 NULL，展示层必须显示「—」。
 */
export function listMetricObservations(
  params: ObservationQuery = {},
  signal?: AbortSignal,
): Promise<MetricObservationList> {
  return api.get<MetricObservationList>(`${BASE}/metric-observations`, {
    query: {
      content_id: params.contentId,
      platform: params.platform,
      date_from: params.dateFrom,
      date_to: params.dateTo,
      caliber_version: params.caliberVersion,
      limit: params.limit ?? 200,
    },
    signal,
  })
}

/** `IN-03`：起一次本域同步 run（202）。窗口 `end <= start` 后端直接 400。 */
export function createMetricSyncRequest(body: MetricSyncRequest): Promise<MetricSyncAccepted> {
  return api.post<MetricSyncAccepted>(`${BASE}/metric-sync-requests`, body, {
    idempotencyKey: body.command_id ?? true,
  })
}

/** `IN-05`：固定数据快照后起报告 run（202）。数据不足时 `conclusion` 留空。 */
export function createReportRequest(body: InsightReportRequest): Promise<ReportAccepted> {
  return api.post<ReportAccepted>(`${BASE}/report-requests`, body, {
    idempotencyKey: body.command_id ?? true,
  })
}

/** `IN-06`：报告结论 + 证据 + 数据指纹（跨租户 404，不泄露存在性）。 */
export function getReport(reportId: string, signal?: AbortSignal): Promise<InsightReportView> {
  return api.get<InsightReportView>(`${BASE}/reports/${encodeURIComponent(reportId)}`, { signal })
}

/**
 * run 快照（`03` §11）。优先用 202 响应里服务端给的 `status_url`，
 * 没有才退回契约路径——不自己拼是常态，退回是兜底。
 */
export function getInsightRun(
  runId: string,
  statusUrl?: string | null,
  signal?: AbortSignal,
): Promise<RunSnapshot> {
  const path = statusUrl && statusUrl.length > 0 ? statusUrl : `${BASE}/runs/${runId}`
  return api.get<RunSnapshot>(path, { signal })
}

/** `IN-04` 的单项（导出给纯函数用，避免页面再 import 一次 types）。 */
export type { MetricObservationView }

// ---------------------------------------------------------------------------
// W4 行业对标（`IN-05 industry_benchmark`，31:148 增量字段；0 点报价）
// ---------------------------------------------------------------------------

/** 对标报告报价动作名（与 `marketQuote()` 同风格：试点 0 点，不编造点数）。 */
export const BENCHMARK_QUOTE_ACTION = 'insight.industry_benchmark'

/** 模型版本试点占位（模型目录未接；R1 允许可选，传 null 时不下发）。 */
export const INSIGHT_BENCHMARK_MODEL_VERSION_ID = 'insight-benchmark-default'

/** InsightPage 里对标报告 run 的观测键（与既有 `report` 键分开，不污染 `reportRun`）。 */
export const BENCHMARK_RUN_KEY = 'benchmark-report'

/** 对标报告 0 点报价（`quote_id`/`action` 与后端校验器允许的最小形状一致）。 */
export function benchmarkQuote(): MarketQuote {
  return { quote_id: BENCHMARK_QUOTE_ACTION, action: BENCHMARK_QUOTE_ACTION, cost_points: 0 }
}

export interface IndustryBenchmarkInput {
  targetIds: readonly string[]
  window: { from: string; to: string }
  caliberVersion: string
  cohortRef: string
  /** `Asia/Shanghai`（缺省）或 `UTC`。 */
  timezone?: string
  /** R5 展示型分档：`all`（缺省）或 `le3d/4-7d/8-14d/15-30d/gt30d`。 */
  observationAge?: string
  /** 缺省用试点占位常量；显式传 `null` 则不下发。 */
  modelVersionId?: string | null
  /** 稳定幂等键（见 `benchmarkIdempotencyKey`）。 */
  commandId?: string | null
}

/** 稳定幂等键：同一 (cohort_ref, target_ids, window) 复用同一键，换意图即换键。 */
export function benchmarkIdempotencyKey(
  cohortRef: string,
  targetIds: readonly string[],
  window: { from: string; to: string },
): string {
  const basis = [
    cohortRef.trim(),
    targetIds.map((id) => id.trim()).join(','),
    window.from.trim(),
    window.to.trim(),
  ].join('|')
  const fnv = (seed: number): string => {
    let hash = seed >>> 0
    for (let index = 0; index < basis.length; index += 1) {
      hash ^= basis.charCodeAt(index)
      hash = Math.imul(hash, 0x01000193) >>> 0
    }
    return hash.toString(16).padStart(8, '0')
  }
  return `bmk-${window.from.trim()}-${window.to.trim()}-${fnv(0x811c9dc5)}${fnv(0x9e3779b9)}`.slice(0, 150)
}

/**
 * 构造 `IN-05 industry_benchmark` 请求体（纯函数，**只产出 31:148 字段**）。
 *
 * 绝不产出 `target_id/date_from/date_to`/`content_id`：后端对
 * `industry_benchmark` 混传旧字段直接 422（R1 方案 A）。
 */
export function buildIndustryBenchmarkRequest(input: IndustryBenchmarkInput): InsightReportRequest {
  const targetIds = Array.from(
    new Set(input.targetIds.map((id) => id.trim()).filter((id) => id.length > 0)),
  ).slice(0, 20)
  const timezone = input.timezone === 'UTC' ? 'UTC' : 'Asia/Shanghai'
  const observationAge =
    input.observationAge && (OBSERVATION_AGE_VALUES as readonly string[]).includes(input.observationAge)
      ? input.observationAge
      : 'all'
  const request: InsightReportRequest = {
    report_type: REPORT_TYPE.INDUSTRY_BENCHMARK,
    target_ids: targetIds,
    window_start: input.window.from,
    window_end: input.window.to,
    caliber_version: input.caliberVersion,
    cohort_ref: input.cohortRef,
    quote: benchmarkQuote(),
    timezone,
    observation_age: observationAge,
  }
  const modelVersionId =
    input.modelVersionId === undefined ? INSIGHT_BENCHMARK_MODEL_VERSION_ID : input.modelVersionId
  if (modelVersionId) {
    request.model_version_id = modelVersionId
  }
  if (input.commandId) {
    request.command_id = input.commandId
  }
  return request
}
