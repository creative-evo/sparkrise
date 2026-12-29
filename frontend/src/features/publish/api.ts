/**
 * `/publish` 的请求封装（`03` DS-03~DS-06 + AS-25/AS-28 + run 观测）。
 *
 * ## 为什么又开一个 `features/publish`
 *
 * `features/schedule-publish` 只封装了「发布任务本身」的 5 个写接口，
 * 而重做后的分发页还要读三样别的东西：
 *
 * | 用途 | 接口 | 路径归属 |
 * | --- | --- | --- |
 * | 成品（可外发的产物） | `AS-25 GET /asset/artifacts` | 本文件 |
 * | 成品导出（MVP 主交付） | `AS-28 POST /asset/export-requests` | 本文件 |
 * | 每个平台 run 的真实结果 | `GET /distribution/runs/{run_id}` | 本文件 |
 *
 * **路径仍然只写一处**：发布任务/对账/转导出的路径留在
 * `features/schedule-publish/api.ts`（那边是契约行号的直接出处），本文件
 * 只 re-export，页面统一从 `@/features/publish` 拿，不再自己拼字符串。
 *
 * ## 分页显式翻页
 *
 * `AS-25` 与 `PL-09` 都返回 `Page{items,next_cursor}`。分发页需要的是
 * 「全量集合」（用户要能选到任何一条成品/条目），所以跟 `next_cursor`
 * 翻到底，上限 20 页；撞上限**报错**而不是静默少数据（同
 * `plan-calendar/api.ts` 的理由）。
 */

import { api } from '@/app/providers/http'
import type {
  ArtifactView,
  BusinessNodeView,
  ContentItemView,
  Page,
  Revision,
  RunSnapshot,
} from '@/shared/api/types'
import { getContentItem, listContentItems, listPlans } from '@/features/plan-calendar/api'

const ASSET_BASE = '/api/v1/asset'
const DISTRIBUTION_BASE = '/api/v1/distribution'

export {
  createPublishTasks,
  getManualExportStatus,
  listPublishTasks,
  requestManualExport,
  requestReconciliation,
} from '@/features/schedule-publish/api'

export type { PlanView } from '@/shared/api/types'

const PAGE_LIMIT = 200
const MAX_PAGES = 20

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

// ---- AS-25 成品（产物） ---------------------------------------------------

/**
 * 取当前素材库的**根业务节点**（`AS-32`）。
 *
 * 为什么需要它：`AS-25` 的 `business_node_id` 是必填，而分发页的会话上下文
 * 只有 tenant/workspace/library 三层（`AC-05` 没有节点层）。业务树立
 * 单个根时（本仓种子数据就是这样），`parent_node_id === null` 的那一行
 * 就是根节点。**不是猜**：拿不到根节点就把「成品」判为不可解析，
 * 页面据此禁用外发并写明原因，不会退化成用 library_id 冒充节点。
 *
 * ## 为什么显式翻页而不是「取第一页 200 条」
 *
 * 根节点可能不在第一页：节点按 `created_at DESC` 排（`31` §1 默认排序），
 * 库大了以后根节点会被后建的节点挤到后面。取一页就在页内找根，命中不了
 * 会返回 `null`——页面于是把「有成品」误判成「成品不可解析」并禁用外发，
 * 这种失败**看起来像权限问题**，最难排查。
 *
 * ## 为什么是「命中即停」而不是复用 `fetchAllPages`
 *
 * 这个函数只要**一个根节点**，不要全量：`fetchAllPages` 会一直翻到
 * `next_cursor === null` 才返回，节点涨到 5 页时为找 1 个根就要发 5 个请求。
 * 所以这里手写循环，**每页里找到 `parent_node_id === null` 就 `break`**，
 * 与注释描述的行为一致。`MAX_PAGES` 仍是防「游标不收敛」的硬上限，
 * 撞上限按「没找到」处理（返回 `null`，页面据此禁用外发并写明原因）。
 *
 * `AS-32` 要求 `asset_manage`，所以这个函数只在具备该能力时调用。
 */
export async function getRootNodeId(
  libraryId: string,
  signal?: AbortSignal,
): Promise<string | null> {
  let cursor: string | null = null
  for (let page = 0; page < MAX_PAGES; page += 1) {
    // 显式标注：`cursor` 由本页结果推出，不标注会形成自引用推断（TS7022）
    const result: Page<BusinessNodeView> = await api.get<Page<BusinessNodeView>>(
      `${ASSET_BASE}/business-nodes`,
      {
        query: { library_id: libraryId, cursor, limit: PAGE_LIMIT },
        signal,
      },
    )
    const root = result.items.find((node) => node.parent_node_id === null)
    if (root) {
      return root.node_id
    }
    cursor = result.next_cursor
    if (cursor === null) {
      return null
    }
  }
  return null
}

/**
 * 某个业务节点下的**未归档**成品。
 *
 * `archived` 下推到后端过滤：归档产物不能外发（`ArtifactView.archived`），
 * 让它们进列表只会让用户选中一个必然被拒的版本。
 */
export function listArtifacts(
  businessNodeId: string,
  signal?: AbortSignal,
): Promise<ArtifactView[]> {
  return fetchAllPages<ArtifactView>('成品列表', (cursor) =>
    api.get<Page<ArtifactView>>(`${ASSET_BASE}/artifacts`, {
      query: {
        business_node_id: businessNodeId,
        archived: false,
        cursor,
        limit: PAGE_LIMIT,
      },
      signal,
    }),
  )
}

// ---- 可发布的内容条目 ----------------------------------------------------

export interface ContentCandidate {
  content: ContentItemView
  planId: string
}

/**
 * 可发布的内容条目：**逐个计划**取条目。
 *
 * 为什么不是「一个接口拿全量」：`PL-09` 以 `plan_id` 为必填（日历语义），
 * 后端没有跨计划列条目的端点。计划数在这里是个位数（当前 8 个），
 * 逐计划并发取一次比让后端临时开一个越界端点更安全。
 */
export async function listPublishableContents(signal?: AbortSignal): Promise<ContentCandidate[]> {
  const plans = await listPlans(signal)
  const perPlan = await Promise.all(
    plans.map(async (plan) => {
      const items = await listContentItems({ planId: plan.plan_id }, signal)
      return items.map((content) => ({ content, planId: plan.plan_id }))
    }),
  )
  return perPlan.flat()
}

export { getContentItem }

// ---- run 真实状态 --------------------------------------------------------

/**
 * 单个平台发布任务的 run 快照。
 *
 * 为什么必须读 run：`DS-04` 的 `status` 只说明「本地状态机走到哪」，
 * 而「为什么没发出去」在 run 的 `error_code` 上（当前环境必然是
 * `PortNotConfiguredError`——适配器端口未注册）。不读 run 就只能写
 * 「失败」而不能写**原因**。
 */
export function getPublishRun(runId: string, signal?: AbortSignal): Promise<RunSnapshot> {
  return api.get<RunSnapshot>(`${DISTRIBUTION_BASE}/runs/${runId}`, { signal })
}

/**
 * 批量取 run 快照，**限制并发**（默认 4；不 `Promise.all` 逐行无上限）。
 *
 * - 只对未终结任务调用（终态任务不再查询，避免 10 倍历史量时请求放大）；
 * - 单个 run 取不到不影响别的行（返回 null，由该行回退到任务自身字段）；
 * - 换范围/切页时 `signal` 中止，不再写回旧响应。
 */
export async function getPublishRuns(
  runIds: string[],
  signal?: AbortSignal,
  concurrency = 4,
): Promise<Record<string, RunSnapshot | null>> {
  const unique = Array.from(new Set(runIds.filter((id) => Boolean(id))))
  const out: Record<string, RunSnapshot | null> = {}
  if (unique.length === 0) {
    return out
  }
  const limit = Math.max(1, Math.min(concurrency, unique.length))
  let cursor = 0
  async function worker(): Promise<void> {
    while (cursor < unique.length) {
      const index = cursor
      cursor += 1
      const runId = unique[index]
      if (signal?.aborted) {
        return
      }
      try {
        out[runId] = await getPublishRun(runId, signal)
      } catch {
        out[runId] = null
      }
    }
  }
  await Promise.all(Array.from({ length: limit }, () => worker()))
  return out
}

// ---- AS-28 导出申请 ------------------------------------------------------

export interface AssetExportRequest {
  business_node_id: string
  /** 来源服务：本页固定 `distribution`（导出的是分发用的素材）。 */
  source_service: string
  artifact_id?: string | null
  content_id?: string | null
  source_revision?: Revision
  formats: string[]
  command_id?: string | null
}

export interface AssetExportAccepted {
  record_id: string
  status: string
  accepted: boolean
  idempotent: boolean
  formats: string[]
}

/** AS-28 导出记录查询（GET /export-requests/{record_id}）。 */
export interface AssetExportStatus {
  record_id: string
  status: string
  formats: string[]
  size_bytes?: number | null
  download_url?: string | null
  download_expires_at?: string | null
}

/**
 * `AS-28` 导出申请（202，`status=pending`）。
 *
 * 受理后由 `asset.export` run 真产出素材包；查询与下载走
 * {@link getAssetExportStatus}（`completed` 才给签名 URL）。
 */
export function requestAssetExport(
  body: AssetExportRequest,
  idempotencyKey: string,
): Promise<AssetExportAccepted> {
  return api.post<AssetExportAccepted>(`${ASSET_BASE}/export-requests`, body, { idempotencyKey })
}

/**
 * `AS-28` 落地：查导出记录状态与下载地址。
 *
 * 只有 `completed` 才给 `download_url`（签名短时效）；`pending` 是「导出中」，
 * `failed` 是「失败」。调用方按状态轮询，不要用一次 GET 的 `pending` 当终态。
 */
export function getAssetExportStatus(
  recordId: string,
  signal?: AbortSignal,
): Promise<AssetExportStatus> {
  return api.get<AssetExportStatus>(`${ASSET_BASE}/export-requests/${recordId}`, { signal })
}
