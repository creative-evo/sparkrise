/**
 * plan 模块的请求封装。**路径只写在这一次**，页面不拼字符串。
 *
 * 全部走 `app/providers/http` 的 `api`（CSRF / epoch 守卫 / 401 回调都在那一层），
 * 这里只负责「路径 + `If-Match` + 幂等键」这三件与 plan 契约相关的事。
 *
 * `If-Match` 为什么在 helper 里统一加：`PL-03/05/06` 与 `PL-04` 的 PATCH/写
 * 动作都要求「我知道我改的是哪一版」（`31` §15，缺失直接 428）。散落在页面里
 * 手写 header，漏一个就变成静默覆盖——这是最不该靠自觉的事。
 */

import { api } from '@/app/providers/http'
import type {
  ConfirmationRequest,
  ConfirmationResult,
  ContentItemView,
  CreateContentItemRequest,
  CreatePlanRequest,
  CreateRevisionRequest,
  Page,
  PlanView,
  ReversionAccepted,
  ReversionRequest,
  Revision,
  RevisionCreated,
  RevisionSummary,
  RunSnapshot,
  ScriptRevisionView,
  UpdateContentItemRequest,
  UpdatePlanRequest,
} from '@/shared/api/types'

const BASE = '/api/v1/plan'

export type { ScriptRevisionView }

/**
 * `PL-02` / `PL-08` 的 202 响应。
 *
 * `shared/api/types.ts: RunAccepted` 只列了 6 个字段，后端
 * （`plan/api/routes/plans.py: RunAccepted`）还给了 `owner_service` /
 * `status_url` / `events_url`。缺了 `status_url` 就只能自己拼
 * `/api/v1/plan/runs/{id}`——后端一改路由就静默失效，所以这里补全，
 * 页面优先用服务端给的那条路径。
 */
export interface PlanRunAccepted {
  plan_id: string
  run_id: string
  run_type: string
  status: string
  accepted: boolean
  note: string
  owner_service?: string
  status_url?: string
  events_url?: string
  /**
   * **只有 `PL-08` 导出受理才回填**（后端 `plans.py: RunAccepted.record_id`）：
   * 导出记录（`asset_export_record`）的 ID，拿它去 `PL-11` 查状态与下载地址。
   *
   * 生成类受理（`PL-02`）没有这条路——强制填假 ID 会让页面把「生成」
   * 也当成「有文件可下」。
   */
  record_id?: string | null
}

/** `PL-02` 生成请求体（**不接受脚本正文**，只接受输入引用）。 */
export interface PlanGenerationRequest {
  knowledge_ids?: string[]
  input_snapshot?: Record<string, unknown>
  template_id?: string | null
}

/**
 * `PL-08` 导出请求体。
 *
 * **只有 `docx` / `xlsx`**：后端 `plans.py: ExportRequest` 的 pattern 是
 * `^(docx|xlsx)$`，写 `pdf|mp4|zip` 会 422 被入口直接拒。
 *
 * 历史上这里是五格式联合（照抄契约原文），但那三个格式没有渲染器，
 * 放行只会让 run 走到 `dead` 而用户等一个永远不会完成的导出。已按裁决
 * 收窄（`03` PL-08 行同步，见 `WL-208` / 台账 `PL-12`）。要支持新格式，
 * 先补 `plan/application/export_render.py` 再改两处，顺序不能反。
 */
export interface PlanExportRequest {
  export_format: 'docx' | 'xlsx'
  include?: string[]
  plan_revision?: Revision
}

/** `If-Match: <revision>`（后端接受裸数字或 ETag 引号写法；字符串原样透传不转 number）。 */
function ifMatch(revision: Revision): Record<string, string> {
  return { 'If-Match': revision }
}

/**
 * 单页请求的分页上限（`31` §1 通用 ListQuery 上界 200）。
 * 取上界是为了少翻几页，不是业务约束。
 */
const PAGE_LIMIT = 200

/** 翻页硬上限。**超过就报错，不静默截断**：少数据比报错更难发现。 */
const MAX_PAGES = 20

/**
 * 跟 `next_cursor` 翻到 `null`，把多页拼成一个数组。
 *
 * ## 为什么这两个列表要「一次拿全量」
 *
 * `GET /plan/plans` 与 `GET /plan/content-items` 改成了 `Page{items,next_cursor}`
 * （`31:115` / `31:209`），但页面的用法是「全量集合」：
 * - 计划列表是下拉选择器，缺一项用户就没法选到那个计划；
 * - 日历页要渲染整月/整周的全部条目，缺一格就是空白日期。
 *
 * 正确做法是**前端显式翻页**，而不是让后端退回裸数组——后端分页是为了
 * 单次响应不超字节硬界，前端需要全量是另一层需求。
 *
 * 硬上限 `MAX_PAGES` 是防「游标不收敛」的死循环：20 页 × 200 条已经远超
 * 这些页面的合理容量，真撞上说明后端游标有问题，此时报错比静默截断好。
 */
async function fetchAllPages<T>(
  what: string,
  fetchPage: (cursor: string | null) => Promise<Page<T>>,
): Promise<T[]> {
  const out: T[] = []
  let cursor: string | null = null
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const result = await fetchPage(cursor)
    out.push(...result.items)
    cursor = result.next_cursor
    if (cursor === null) {
      return out
    }
  }
  throw new Error(`${what}超过 ${MAX_PAGES} 页仍未取完，已中止（避免静默少数据）`)
}

// ---- PL-01 计划 -----------------------------------------------------------

export function listPlans(signal?: AbortSignal): Promise<PlanView[]> {
  return fetchAllPages<PlanView>('计划列表', (cursor) =>
    api.get<Page<PlanView>>(`${BASE}/plans`, {
      query: { cursor, limit: PAGE_LIMIT },
      signal,
    }),
  )
}

export function createPlan(body: CreatePlanRequest): Promise<PlanView> {
  return api.post<PlanView>(`${BASE}/plans`, body, { idempotencyKey: true })
}

export function updatePlan(body: UpdatePlanRequest, revision: Revision): Promise<PlanView> {
  return api.patch<PlanView>(`${BASE}/plans`, body, { headers: ifMatch(revision) })
}

// ---- PL-09 / PL-03 内容项 -------------------------------------------------

export function listContentItems(
  params: { planId: string; from?: string; to?: string },
  signal?: AbortSignal,
): Promise<ContentItemView[]> {
  return fetchAllPages<ContentItemView>('日历条目', (cursor) =>
    api.get<Page<ContentItemView>>(`${BASE}/content-items`, {
      // 后端参数名是 date_from/date_to（不是 from/to）；
      // 不传区间＝该计划的所有条目（分发页要跨周期取「可发布的条目」）
      query: {
        plan_id: params.planId,
        date_from: params.from || undefined,
        date_to: params.to || undefined,
        cursor,
        limit: PAGE_LIMIT,
      },
      signal,
    }),
  )
}

export function createContentItem(body: CreateContentItemRequest): Promise<ContentItemView> {
  return api.post<ContentItemView>(`${BASE}/content-items`, body, { idempotencyKey: true })
}

export function getContentItem(contentId: string, signal?: AbortSignal): Promise<ContentItemView> {
  return api.get<ContentItemView>(`${BASE}/content-items/${contentId}`, { signal })
}

export function updateContentItem(
  contentId: string,
  body: UpdateContentItemRequest,
  revision: Revision,
): Promise<ContentItemView> {
  return api.patch<ContentItemView>(`${BASE}/content-items/${contentId}`, body, {
    headers: ifMatch(revision),
  })
}

// ---- PL-04 / PL-07 脚本修订 ----------------------------------------------

export function listScriptRevisions(
  contentId: string,
  signal?: AbortSignal,
): Promise<RevisionSummary[]> {
  // `PL-04` GET 改成 `Page{items,next_cursor}`（`31:121`），但脚本修订历史
  // 面板要**全列**（用户要能翻到 v1），所以这里显式跟游标翻页，
  // 而不是让后端退回裸数组——分页是为了单次响应不超字节硬界。
  return fetchAllPages<RevisionSummary>('脚本修订历史', (cursor) =>
    api.get<Page<RevisionSummary>>(
      `${BASE}/content-items/${contentId}/script-revisions`,
      { query: { cursor, limit: PAGE_LIMIT }, signal },
    ),
  )
}

/**
 * 新增修订 = 「编辑脚本」的**唯一**写法。
 *
 * 为什么不 PATCH 现行版本：`03` PL-03「主脚本内容由修订表维护」＋ PL-04
 * 「POST 新增修订，确认前不可生产」。版本不可变是「确认锁版本」的前提——
 * 允许就地改正文，`confirmed_hash` 就会与内容脱节，系统会拿旧确认去生产
 * 新内容。`If-Match` 在切指针的 CAS 里同时充当幂等闸门（重放必 409）。
 */
export function createScriptRevision(
  contentId: string,
  body: CreateRevisionRequest,
  revision: Revision,
): Promise<RevisionCreated> {
  return api.post<RevisionCreated>(`${BASE}/content-items/${contentId}/script-revisions`, body, {
    headers: ifMatch(revision),
  })
}

export function getScriptRevision(
  scriptRevisionId: string,
  signal?: AbortSignal,
): Promise<ScriptRevisionView> {
  return api.get<ScriptRevisionView>(`${BASE}/script-revisions/${scriptRevisionId}`, { signal })
}

// ---- PL-05 确认 / PL-06 回退 ---------------------------------------------

export function confirmScript(
  contentId: string,
  body: ConfirmationRequest,
  revision: Revision,
): Promise<ConfirmationResult> {
  return api.post<ConfirmationResult>(`${BASE}/content-items/${contentId}/confirmations`, body, {
    headers: ifMatch(revision),
  })
}

/**
 * 回退到已确认版本。服务端会**新建一条草稿**并强制 `requires_reconfirmation`，
 * 所以它既不改历史、也不顺延旧批准——UI 必须把这点讲清楚。
 */
export function requestReversion(
  contentId: string,
  body: ReversionRequest,
  revision: Revision,
): Promise<ReversionAccepted> {
  return api.post<ReversionAccepted>(
    `${BASE}/content-items/${contentId}/reversion-requests`,
    body,
    { headers: ifMatch(revision), idempotencyKey: true },
  )
}

// ---- PL-02 生成请求 / PL-08 导出 / PL-11 run 观测 -------------------------

/**
 * `PL-02`：按计划生成日历条目。**202 只表示受理**，条目由 `plan.generate`
 * run 产出；UI 必须展示 run 的真实状态，不能自己写「已生成 N 条」。
 */
export function requestPlanGeneration(
  planId: string,
  body: PlanGenerationRequest,
): Promise<PlanRunAccepted> {
  return api.post<PlanRunAccepted>(`${BASE}/plans/${planId}/generation-requests`, body, {
    idempotencyKey: true,
  })
}

/**
 * `PL-08`：导出命令交 asset 域，返回 run 与 `record_id`。
 *
 * **202 只表示受理。** 执行器已就绪（`runtime/task_handlers.py:162` 的
 * `("plan", "plan.export")` → `execute_export_run`），真链路已实证可用：
 * run 会走 `queued → running → succeeded`，产物落对象存储，
 * `record_id` 经 `PL-11`（`GET /plans/{id}/export-requests/{record_id}`）
 * 查到状态与现签下载 URL（`completed` 才给 URL）。
 *
 * 所以页面**不打**「已导出」——那是要等 run 到终态 + 拿到下载地址才成立的
 * 结论；但也不再需要因为「没有执行器」而禁用。要展示的是真实状态。
 */
export function requestPlanExport(
  planId: string,
  body: PlanExportRequest,
): Promise<PlanRunAccepted> {
  return api.post<PlanRunAccepted>(`${BASE}/plans/${planId}/export-requests`, body, {
    idempotencyKey: true,
  })
}

/**
 * run 快照（`03` §11）。优先用 202 响应里服务端给的 `status_url`，
 * 没有才退回契约路径——不自己拼是常态，退回是兜底。
 */
export function getPlanRun(
  runId: string,
  statusUrl?: string | null,
  signal?: AbortSignal,
): Promise<RunSnapshot> {
  const path = statusUrl && statusUrl.length > 0 ? statusUrl : `${BASE}/runs/${runId}`
  return api.get<RunSnapshot>(path, { signal })
}

/**
 * `PL-11` 导出记录查询的响应（后端 `plans.py: PlanExportView`，`extra="forbid"`）。
 *
 * ## `status` 是**记录**状态，不是 run 状态
 *
 * run 有 `queued/running/succeeded/...`，导出记录只有
 * `pending / completed / failed` 三态。页面必须按记录状态决定「能不能下载」：
 * - `completed`：`download_url` 才是现签的 5 分钟地址，`size_bytes` 才有意义；
 * - `pending` / `failed`：**`download_url` 为 `null`**，此时说「已导出」就是伪造。
 *
 * `status` 保持 `string`（后端返回裸 str，不在前端臆造联合类型），
 * 展示层经 `plan-calendar/labels.ts` 的映射中文化，绝不把原值上屏。
 */
export interface PlanExportView {
  record_id: string
  plan_id: string
  /** 导出格式（`docx` / `xlsx`）——只作对账用，不上屏。 */
  export_format: string
  status: string
  size_bytes: number | null
  /** 对象键不是下载凭据（下载必须走 `download_url`）；只作运维对账。 */
  object_key: string | null
  download_url: string | null
  download_expires_at: string | null
  revision: Revision
  updated_at: string | null
}

/**
 * `PL-11`：查一次导出的状态与受控下载地址（只读，轮询安全）。
 *
 * 路径只写在这一处：页面拿 `PL-08` 202 里的 `record_id` 调它，
 * 不自己拼 `/export-requests/{id}`。
 */
export function getPlanExport(
  planId: string,
  recordId: string,
  signal?: AbortSignal,
): Promise<PlanExportView> {
  return api.get<PlanExportView>(`${BASE}/plans/${planId}/export-requests/${recordId}`, { signal })
}
