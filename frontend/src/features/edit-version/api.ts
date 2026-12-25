/**
 * 编辑版本相关请求（`PR-04`~`PR-09`）。**路径只写在这一次**，页面不拼字符串。
 *
 * 写法照 `features/plan-calendar/api.ts`：
 * - `If-Match` 在 helper 里统一注入（散落在页面里手写 header，漏一个就变静默覆盖）；
 * - 幂等键由调用方给（一次业务意图一个键，重试复用）；
 * - 分页**显式翻页**，不假装后端会一次给完。
 *
 * ## 没有任何 GET 会「顺手」建版本
 *
 * 建版本只有 {@link createEditVersion}，它的调用方必须是用户点按钮
 * （`03` PR-04「明确创建；GET 从不自动新建」/ PR-09「不因查询自动创建版本」）。
 *
 * ## 为什么这里还带报价与 run 快照
 *
 * `PR-07`/`PR-08` 在未配置动作定价时直接 503 `E0011`（「未配置动作定价不发
 * 供应商请求」），所以提交前必须先问 `AC-12` 拿 `pricing_policy_id` +
 * `cost_points`。202 之后要看到底跑到哪，只能问 `status_url`（`03` §11），
 * 因此 run 快照也放在同一层——页面不自己拼 `/api/v1/production/runs/{id}`。
 */

import { api } from '@/app/providers/http'
import type {
  AudioRegenerationRequest,
  CreateEditVersionRequest,
  EditConfirmationRequest,
  EditRunAccepted,
  EditVersionListResponse,
  EditVersionSummary,
  EditVersionView,
  PointsQuoteView,
  Revision,
  RunSnapshot,
  ShotRegenerationRequest,
  UpdateEditVersionRequest,
} from '@/shared/api/types'

/** `PR-04`~`PR-09` 的唯一路径常量。 */
const EDITS_PATH = '/api/v1/production/edit-versions'
/** `AC-12` 报价。 */
const QUOTES_PATH = '/api/v1/account/points-quotes'

/**
 * 镜头 / 音频重生成的报价动作名。
 *
 * 后端按 `account_business_policy.policy_body.actions[<action>]` 查价
 * （`account/api/routes/points_quotes.py`）。动作没配就 503 `E0011`——
 * 前端据此把按钮禁用并写「该动作暂未开放（定价未配置）」。
 *
 * `video.audio_regen` 在当前 `points-pricing.v1` 策略里**没有**条目，
 * 所以音频类动作一律走不通；这是后端口径，不是前端猜的。
 */
export const SHOT_REGEN_ACTION = 'video.shot_regen'
export const AUDIO_REGEN_ACTION = 'video.audio_regen'

/** 单页上限（后端 `limit` 上界 200）。 */
const PAGE_LIMIT = 200
/** 翻页硬上限：撞上说明游标不收敛，报错比静默少数据好。 */
const MAX_PAGES = 20

/** `If-Match: <revision>`（后端接受裸数字或 ETag 引号写法；字符串原样透传不转 number）。 */
function ifMatch(revision: Revision): Record<string, string> {
  return { 'If-Match': revision }
}

// ---------------------------------------------------------------------------
// PR-09 列表
// ---------------------------------------------------------------------------

/** 取一页（游标显式传入）。 */
export function listEditVersionPage(
  taskId: string,
  cursor: string | null,
  signal?: AbortSignal,
): Promise<EditVersionListResponse> {
  return api.get<EditVersionListResponse>(EDITS_PATH, {
    query: { task_id: taskId, cursor: cursor ?? undefined, limit: PAGE_LIMIT },
    signal,
  })
}

/**
 * 跟 `next_cursor` 翻到 `null`，把多页拼成数组。
 *
 * 版本面板要**全列**（用户要能翻到 v1），缺一版就没法对比/回退。
 * 显式翻页而不是让后端退回裸数组：后端分页是为了单次响应不超字节硬界。
 */
export async function listEditVersions(
  taskId: string,
  signal?: AbortSignal,
): Promise<EditVersionSummary[]> {
  const out: EditVersionSummary[] = []
  let cursor: string | null = null
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const result = await listEditVersionPage(taskId, cursor, signal)
    out.push(...result.items)
    cursor = result.next_cursor
    if (cursor === null) {
      return out
    }
  }
  throw new Error(`编辑版本列表超过 ${MAX_PAGES} 页仍未取完，已中止（避免静默少数据）`)
}

// ---------------------------------------------------------------------------
// PR-05 读 / 存草稿
// ---------------------------------------------------------------------------

/** `PR-05` GET：读一个版本（**不创建**）。 */
export function getEditVersion(editId: string, signal?: AbortSignal): Promise<EditVersionView> {
  return api.get<EditVersionView>(`${EDITS_PATH}/${editId}`, { signal })
}

/**
 * `PR-05` PATCH：存草稿。`If-Match` 必带，冲突由后端 409（`E0005`）返回。
 *
 * `tracks` / `style_params` / `subtitles` 是**同一次 CAS**：拆三次会让
 * 「轨道改了但字幕没改」的中间态被渲染出来，`timeline_hash` 也会与真实
 * 组合不一致。
 */
export function patchEditVersion(
  editId: string,
  body: UpdateEditVersionRequest,
  revision: Revision,
): Promise<EditVersionView> {
  return api.patch<EditVersionView>(`${EDITS_PATH}/${editId}`, body, {
    headers: ifMatch(revision),
  })
}

// ---------------------------------------------------------------------------
// PR-04 显式创建
// ---------------------------------------------------------------------------

/** `PR-04`：**显式创建**。`command_id` 与 `Idempotency-Key` 同值，重试不产生第二版。 */
export function createEditVersion(
  body: CreateEditVersionRequest,
  idempotencyKey: string,
): Promise<EditVersionView> {
  return api.post<EditVersionView>(
    EDITS_PATH,
    { ...body, command_id: idempotencyKey },
    { idempotencyKey },
  )
}

// ---------------------------------------------------------------------------
// PR-06 确认（受控渲染）
// ---------------------------------------------------------------------------

/** `PR-06`：确认 = 固定版本 + `input_hash`（= 服务端算的 `timeline_hash`）。 */
export function requestEditConfirmation(
  editId: string,
  body: EditConfirmationRequest,
  revision: Revision,
  idempotencyKey: string,
): Promise<EditRunAccepted> {
  return api.post<EditRunAccepted>(
    `${EDITS_PATH}/${editId}/confirmation-requests`,
    { ...body, command_id: idempotencyKey },
    { headers: ifMatch(revision), idempotencyKey },
  )
}

// ---------------------------------------------------------------------------
// PR-07 镜头重生成 / PR-08 音频重生成
// ---------------------------------------------------------------------------

/** `PR-07`：单镜头重生成（子 run，不覆盖父编辑）。 */
export function requestShotRegeneration(
  editId: string,
  body: ShotRegenerationRequest,
  idempotencyKey: string,
): Promise<EditRunAccepted> {
  return api.post<EditRunAccepted>(
    `${EDITS_PATH}/${editId}/shot-regeneration-requests`,
    { ...body, command_id: idempotencyKey },
    { idempotencyKey },
  )
}

/** `PR-08`：音频重生成（`kind` 只能是 `voice` / `bgm`，`expected_revision` 是应用闸门）。 */
export function requestAudioGeneration(
  editId: string,
  body: AudioRegenerationRequest,
  idempotencyKey: string,
): Promise<EditRunAccepted> {
  return api.post<EditRunAccepted>(
    `${EDITS_PATH}/${editId}/audio-generation-requests`,
    { ...body, command_id: idempotencyKey },
    { idempotencyKey },
  )
}

// ---------------------------------------------------------------------------
// AC-12 报价
// ---------------------------------------------------------------------------

/**
 * 问价。**不消耗点数、不发供应商请求**，动作没配价就 503 `E0011`。
 *
 * `input_hash` 参与签名：换镜头 / 换父 revision 就是另一份报价。
 */
export function requestActionQuote(
  action: string,
  inputHash: string,
  parameters: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<PointsQuoteView> {
  return api.post<PointsQuoteView>(
    QUOTES_PATH,
    { action, input_hash: inputHash, parameters },
    { signal },
  )
}

/** 镜头重生成报价（`input_hash` 由页面按 `editId:revision:shotId` 组）。 */
export function requestShotRegenQuote(
  inputHash: string,
  signal?: AbortSignal,
): Promise<PointsQuoteView> {
  return requestActionQuote(
    SHOT_REGEN_ACTION,
    inputHash,
    { purpose: 'shot_regeneration' },
    signal,
  )
}

/** 音频重生成报价（`kind` 进 parameters，同一动作下不同音轨是同一份价）。 */
export function requestAudioRegenQuote(
  inputHash: string,
  kind: 'voice' | 'bgm',
  signal?: AbortSignal,
): Promise<PointsQuoteView> {
  return requestActionQuote(
    AUDIO_REGEN_ACTION,
    inputHash,
    { purpose: 'audio_regeneration', kind },
    signal,
  )
}

// ---------------------------------------------------------------------------
// 观测：202 之后只能问 run
// ---------------------------------------------------------------------------

/**
 * run 快照（`03` §11）。优先用 202 里的 `status_url`；没有才退回契约路径
 * ——不自己拼是常态，退回是兜底。
 */
export function getRunSnapshot(
  runId: string,
  statusUrl?: string | null,
  signal?: AbortSignal,
): Promise<RunSnapshot> {
  const path =
    statusUrl && statusUrl.length > 0 ? statusUrl : `/api/v1/production/runs/${runId}`
  return api.get<RunSnapshot>(path, { signal })
}
