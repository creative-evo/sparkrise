/**
 * 提交生成相关的请求封装（`AC-12` 报价 / `PR-01` 建任务 / `PR-02` 查单）。
 *
 * 路径只写在这一处；页面不拼 URL，`status_url` 更不拼——它来自 202 响应。
 */

import { api } from '@/app/providers/http'
import { ApiError } from '@/shared/api/errors'
import type {
  CreateGenerationTaskRequest,
  GenerationTaskAccepted,
  GenerationTaskListResponse,
  ModelOptionsView,
  Page,
  PointsAccountView,
  PointsQuoteRequest,
  PointsQuoteView,
  RunSnapshot,
} from '@/shared/api/types'

const QUOTE_PATH = '/api/v1/account/points-quotes'
const TASKS_PATH = '/api/v1/production/generation-tasks'
const MODEL_OPTIONS_PATH = '/api/v1/asset/model-options'
const POINTS_ACCOUNTS_PATH = '/api/v1/account/points-accounts'

/**
 * 报价与签名用的 action 名。后端按 `account_business_policy` 的
 * `actions["video.generate"]` 查价（`points_quotes.py: QUOTE_POLICY_KEY`）。
 */
export const GENERATION_ACTION = 'video.generate'

export function requestPointsQuote(
  body: PointsQuoteRequest,
  signal?: AbortSignal,
): Promise<PointsQuoteView> {
  return api.post<PointsQuoteView>(QUOTE_PATH, body, { signal })
}

/**
 * 创建生成任务。
 *
 * `idempotencyKey` **由调用方持有并复用**：一次业务意图从头到尾同一个键，
 * 所以这里不接受 `true`（自动生成）——那会在每次重试时换键、建出两个任务。
 */
export function createGenerationTask(
  body: CreateGenerationTaskRequest,
  idempotencyKey: string,
): Promise<GenerationTaskAccepted> {
  return api.post<GenerationTaskAccepted>(TASKS_PATH, body, { idempotencyKey })
}

export function listGenerationTasks(
  params: { contentId: string; limit?: number; cursor?: string | null },
  signal?: AbortSignal,
): Promise<GenerationTaskListResponse> {
  return api.get<GenerationTaskListResponse>(TASKS_PATH, {
    query: {
      content_id: params.contentId,
      limit: params.limit ?? 5,
      cursor: params.cursor ?? undefined,
    },
    signal,
  })
}

/**
 * `PR-02` 的**不按内容项收窄**版本：生成页「任务队列」要看本租户最近任务。
 *
 * ## 为什么不把上面那个的 `contentId` 改成可选
 *
 * 超时查单（`useSubmitGeneration.reconcile`）必须按内容项查：不传 `content_id`
 * 就会把整个租户的任务拉回来，`findTaskInWindow` 可能命中**别的条目**刚建的
 * 任务，从而把「本次到底建没建」判错——那是重复提交级别的错。必填参数是
 * 这条约束的唯一护栏，改成可选等于把它变成「默认拉全租户」的静默行为。
 *
 * 所以拆成两个函数：一个必然按内容项查，一个明确表示「最近任务」。
 */
export function listRecentGenerationTasks(
  params: { limit?: number; cursor?: string | null } = {},
  signal?: AbortSignal,
): Promise<GenerationTaskListResponse> {
  return api.get<GenerationTaskListResponse>(TASKS_PATH, {
    query: {
      limit: params.limit ?? 20,
      cursor: params.cursor ?? undefined,
    },
    signal,
  })
}

/**
 * `AS-21` 模型选项（AI 目录能力 ∩ 本库准入策略）。
 *
 * 返回**固定对象** `ModelOptions`（`31:403`），可选项在 `.items` 里。
 * 「没有可用模型」是 200 + 空 `items`，不是错误；只有端口未装配
 * （DB 不可用）才会 503 `E0007`。
 */
export function listModelOptions(
  stage: string,
  signal?: AbortSignal,
): Promise<ModelOptionsView> {
  return api.get<ModelOptionsView>(MODEL_OPTIONS_PATH, { query: { stage }, signal })
}

/** 轮询 `status_url`（服务端给的地址）。返回 `RunSnapshot`。 */
export function fetchRunSnapshot(statusUrl: string, signal?: AbortSignal): Promise<RunSnapshot> {
  return api.get<RunSnapshot>(statusUrl, { signal })
}

/** 单页条数：C4 起后端见到 `limit` 就按 `Page` 返回（数据源最多 2 行，仍保持通用翻页）。 */
export const POINTS_ACCOUNT_PAGE_LIMIT = 50
/** 翻页硬上限：撞上说明游标不收敛，报错比静默截断好。 */
export const POINTS_ACCOUNT_MAX_PAGES = 10

/**
 * `AC-11` 响应双形状：新后端（带分页参数）回 `Page`；滚动部署期/旧后端回裸数组。
 * 兼容窗口结束后可删数组分支（`47`/handoff 后续项）。
 */
export type PointsAccountsResponse = Page<PointsAccountView> | PointsAccountView[]

/**
 * 把两种响应统一成 `Page`：数组 → 包成单页；对象 → 原样取 `Page`。
 *
 * 形状不合法时抛错而不是返回空列表：空列表会被页面渲染成「没有积分账户」，
 * 把协议异常伪装成正常业务空态。
 */
export function normalizePointsAccountsPage(resp: PointsAccountsResponse): Page<PointsAccountView> {
  if (Array.isArray(resp)) {
    return { items: resp, next_cursor: null }
  }
  if (resp && typeof resp === 'object' && Array.isArray((resp as Page<PointsAccountView>).items)) {
    const page = resp as Page<PointsAccountView>
    return { items: page.items, next_cursor: page.next_cursor ?? null }
  }
  throw new ApiError({ kind: 'parse', message: '积分账户响应格式异常' })
}

/** `AC-11` 积分账户：只在有 `data_view_export` 时调用（后端要求该能力）。 */
export async function listPointsAccounts(signal?: AbortSignal): Promise<Page<PointsAccountView>> {
  const items: PointsAccountView[] = []
  let cursor: string | null = null
  for (let page = 0; page < POINTS_ACCOUNT_MAX_PAGES; page += 1) {
    // 逐页发请求前先看 signal：中止后不再请求下一页（传输层的 abort 未必覆盖各页间隙）
    if (signal?.aborted) {
      throw new ApiError({ kind: 'abort', message: '请求已取消' })
    }
    const resp = await api.get<PointsAccountsResponse>(POINTS_ACCOUNTS_PATH, {
      query: { limit: POINTS_ACCOUNT_PAGE_LIMIT, cursor: cursor ?? undefined },
      signal,
    })
    const result = normalizePointsAccountsPage(resp)
    items.push(...result.items)
    cursor = result.next_cursor
    if (cursor === null) {
      return { items, next_cursor: null }
    }
  }
  throw new ApiError({
    kind: 'parse',
    message: `积分账户列表超过 ${POINTS_ACCOUNT_MAX_PAGES} 页仍未取完，已中止（避免静默少数据）`,
  })
}
