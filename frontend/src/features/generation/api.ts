/**
 * 生成页（`/generate`）的请求封装。
 *
 * ## 路径为什么分两处、但不是两套
 *
 * - **报价 / 建任务 / 任务列表 / run 快照** 的唯一路径来源仍是
 *   `features/submit-generation/api.ts`：那一层承载了「一次业务意图一个
 *   幂等键」的状态机，路径若复制一份，迟早会和状态机里用的不是同一条。
 *   这里只做 re-export，页面从本文件进，不直接碰提交层。
 * - 本文件**新增**的只有生成页自己的只读投影：素材库、账单流水、任务详情。
 *
 * `If-Match` 与幂等键的处理不在页面里：本页没有带版本号的写动作
 * （建任务是 `Idempotency-Key`，由 `useSubmitGeneration` 持有并复用），
 * 所以这里也不重复实现一遍 header 逻辑。
 */

import { api } from '@/app/providers/http'
import type {
  AssetView,
  GenerationTaskDetail,
  GenerationTaskListResponse,
  Page,
} from '@/shared/api/types'

export {
  GENERATION_ACTION,
  createGenerationTask,
  fetchRunSnapshot,
  listRecentGenerationTasks,
  requestPointsQuote,
} from '@/features/submit-generation/api'

/** `AS-11` 素材库（混剪提示条要真实素材名，不能编）。 */
const ASSETS_PATH = '/api/v1/asset/assets'
/** `AC-13` 积分流水（「查看账单」的真实来源）。 */
const BILLING_RECORDS_PATH = '/api/v1/account/billing-records'
/** `PR-03` 任务详情。 */
const TASK_PATH = (taskId: string) =>
  `/api/v1/production/generation-tasks/${encodeURIComponent(taskId)}`

/**
 * `AC-13` 账单流水投影（`account/api/routes/billing.py: BillingRecordView`）。
 *
 * **为什么在 feature 里声明而不是塞进 `shared/api/types.ts`**：这个页面只需要
 * 读，字段与后端一一对应；放进共享类型会让「账单」这一块在别的模块看起来也
 * 可用（实际要 `data_view_export` + `content_edit|plan_manage`）。
 */
export interface BillingRecord {
  bill_id: string
  operation: string
  change_points: number
  balance_after: number
  owner_service: string
  reservation_id: string | null
  origin_bill_id: string | null
  refund_kind: string | null
  created_at: string
}

export function listLibraryAssets(
  libraryId: string,
  limit = 30,
  signal?: AbortSignal,
): Promise<Page<AssetView>> {
  return api.get<Page<AssetView>>(ASSETS_PATH, {
    query: { library_id: libraryId, limit },
    signal,
  })
}

export function listBillingRecords(
  pointsAccountId: string,
  limit = 50,
  signal?: AbortSignal,
): Promise<Page<BillingRecord>> {
  return api.get<Page<BillingRecord>>(BILLING_RECORDS_PATH, {
    query: { points_account_id: pointsAccountId, limit },
    signal,
  })
}

/** `PR-03`：拿任务行上的真实 `progress` / `stage` / `error_code`。 */
export function getGenerationTask(
  taskId: string,
  signal?: AbortSignal,
): Promise<GenerationTaskDetail> {
  return api.get<GenerationTaskDetail>(TASK_PATH(taskId), { signal })
}

/** 任务队列上限：队列是「最近任务」，不是全量台账。 */
export const TASK_QUEUE_LIMIT = 20

export type { GenerationTaskListResponse }
