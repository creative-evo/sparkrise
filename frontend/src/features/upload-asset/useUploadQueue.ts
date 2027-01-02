/**
 * 上传队列（每个文件一行，各自独立的 intent 与进度）。
 *
 * `23` §5 原文：「上传列表以每文件 intent 跟踪进度，真正解析/索引状态来自后端；
 * 前端进度只能表示已传字节，不能把传完标成『已写入RAG』」。
 * 所以这里的 `loadedBytes` 只来自直传的 `upload.onprogress`，
 * 而最终态叫 `awaiting-parse`（等待解析），并且 `verifiedSource` 原样
 * 保留服务端的校验依据（`head`/`unknown`）。
 *
 * 串行执行（一次只跑一个文件）是有意的：并发上传互相抢带宽，会让每个文件的
 * 进度都变得不可读；而瓶颈本来就在客户端上行带宽，不在请求数。
 */

import { computed, reactive, ref } from 'vue'

import type { ApiClient } from '@/shared/api/client'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import type { IngestAcceptedView } from '@/shared/api/types'

import {
  AssetRegistrationError,
  createAssetUploader,
  describeUploadError,
  DuplicateAssetError,
  UPLOAD_ENDPOINTS,
  UploadRejectedError,
} from './uploader'
import type { CreateAssetFn, PutObjectFn, UploadPhase } from './uploader'
import { resolveMime } from './validate'

export interface UploadRow {
  /** 本地行 id（不是 object_id：签名过期会换掉意图与对象键）。 */
  id: string
  name: string
  sizeBytes: number
  /** 本地推导的 MIME（重试「只登记」时用它推导 asset_type）。 */
  mime?: string
  phase: UploadPhase
  /** 仅表示**已传字节**，不表示已解析。 */
  loadedBytes: number
  note?: string
  errorMessage?: string
  /** completion 返回的服务端校验依据。 */
  verifiedSource?: string
  /** 第几次尝试（签名过期重申请时 +1）。 */
  attempt: number
  /**
   * 已完成的 upload intent id。只在「字节已上传、主档未登记」时保留，
   * 用来**只重试登记**（不重传字节）。
   */
  intentId?: string
  /** `AS-40` 建出的素材 id；有它就说明素材已进列表。 */
  assetId?: string
  /** 素材首版版本 id：`AS-16` 入库接单的唯一输入。 */
  assetVersionId?: string
  /** 自动提交解析用的幂等键：网络重发复用同一个键，避免重复建任务。 */
  parseCommandId?: string
  /** `AS-16` 受理后的任务号（`AI-03` 用它查进度）。 */
  parseTaskId?: string
  /** 解析任务最新进度（0-100）与阶段，用于展示真实解析状态。 */
  parseProgress?: number
  parseStage?: string
}

export interface UploadQueueDeps {
  /** 上传/登记只用到 post；自动解析轮询需要一个 get（缺省时只提交不轮询）。 */
  api: Pick<ApiClient, 'post'> & Partial<Pick<ApiClient, 'get'>>
  putObject?: PutObjectFn
  digest?: (file: Blob) => Promise<string>
  createAsset?: CreateAssetFn
  /** 解析轮询间隔（毫秒，测试可缩短）；默认 2 秒。 */
  parsePollIntervalMs?: number
  /** 解析轮询上限（毫秒）；超过后停止轮询并提示稍后查看，不伪报失败。 */
  parseMaxPollMs?: number
  /** 解析进入终态（完成/失败）时通知页面刷新列表。 */
  onParseSettled?: (assetId: string) => void
  /**
   * 当前库的挂载节点（通常是库根节点）。
   *
   * 用函数而不是值：切库后队列不重建，取值必须**用当时的上下文**。
   * 拿不到（`null`）时**不上传**——宁可拒绝，也不把字节传上去却没有主档。
   */
  resolveBusinessNodeId?: () => string | null
}

export interface PendingItem {
  row: UploadRow
  file: File
  controller: AbortController
  /** 只重试 `AS-40`：字节与清单都已完成，复用这个 intent。 */
  registrationOnly?: { intentId: string }
}

const TERMINAL_PHASES: readonly UploadPhase[] = [
  'awaiting-parse',
  'parsed',
  'parse-failed',
  'duplicate',
  'register-failed',
  'rejected',
  'failed',
]

const DEFAULT_PARSE_POLL_INTERVAL_MS = 2_000
const DEFAULT_PARSE_MAX_POLL_MS = 10 * 60_000

/** `GET /api/v1/ai/tasks/{task_id}` 的素材解析分支（只建模用到的字段）。 */
interface ParseTaskStatusView {
  task_id?: string
  status: string
  stage?: string | null
  progress?: number | null
  error_code?: string | null
  retryable?: boolean | null
  degrade?: Record<string, unknown> | null
}

function waitWithAbort(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new ApiError({ kind: 'abort', message: '请求已取消' }))
      return
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    function onAbort(): void {
      clearTimeout(timer)
      reject(new ApiError({ kind: 'abort', message: '请求已取消' }))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function parseFailureMessage(view: ParseTaskStatusView): string {
  const code = view.error_code ? String(view.error_code) : ''
  const degrade = view.degrade && typeof view.degrade === 'object' ? view.degrade : null
  const detail = degrade && typeof degrade.message === 'string' ? degrade.message : ''
  if (detail) {
    return `AI 解析失败：${detail}${code ? `（${code}）` : ''}`
  }
  if (code) {
    return `AI 解析失败（${code}）`
  }
  return view.retryable === false ? 'AI 解析失败（不可重试）' : 'AI 解析失败'
}

let rowSeq = 0

export function useUploadQueue(deps: UploadQueueDeps) {
  const uploader = createAssetUploader(deps)
  const rows = reactive<UploadRow[]>([])
  const running = ref(false)

  const pending: PendingItem[] = []
  /** 行的原始 File：重试要用它，行本身不放 File（避免误传入模板）。 */
  const filesById = new Map<string, File>()
  /** 正在执行的那一个（串行，最多 1 个）。 */
  const inflight = new Map<string, AbortController>()
  /** 自动解析（提交 + 轮询）的取消控制器，按行 id 索引。 */
  const parseControllers = new Map<string, AbortController>()

  const activeCount = computed(
    () => rows.filter((row) => !TERMINAL_PHASES.includes(row.phase)).length,
  )
  const hasFinished = computed(() => rows.some((row) => TERMINAL_PHASES.includes(row.phase)))
  /** 已建出主档的素材 id：页面据此刷新列表（上传≠已入库，这一步才是）。 */
  const createdAssetIds = computed(() =>
    rows.map((row) => row.assetId).filter((id): id is string => Boolean(id)),
  )

  function newRow(file: File): UploadRow {
    rowSeq += 1
    return {
      id: `upload-${Date.now().toString(36)}-${rowSeq}`,
      name: file.name,
      sizeBytes: file.size,
      mime: resolveMime(file) ?? undefined,
      phase: 'validating',
      loadedBytes: 0,
      attempt: 1,
    }
  }

  function addFiles(files: readonly File[]): void {
    for (const file of files) {
      rows.push(newRow(file))
      // push 后取回数组里的**响应式代理**：直接改原始对象不会触发渲染
      const row = rows[rows.length - 1] as UploadRow
      filesById.set(row.id, file)
      pending.push({ row, file, controller: new AbortController() })
    }
    void drain()
  }

  async function drain(): Promise<void> {
    if (running.value) {
      return
    }
    running.value = true
    try {
      while (pending.length > 0) {
        const item = pending.shift()
        if (!item) {
          break
        }
        await runOne(item)
      }
    } finally {
      running.value = false
    }
  }

  async function runOne(item: PendingItem): Promise<void> {
    const { row, file, controller } = item
    inflight.set(row.id, controller)
    row.phase = 'validating'
    row.loadedBytes = 0
    row.note = undefined
    row.errorMessage = undefined

    try {
      if (item.registrationOnly) {
        await registerOnly(item, item.registrationOnly.intentId)
        return
      }

      // 没有挂载点就不传字节：传上去却建不了主档 = 对象存储里多一份孤儿数据
      const businessNodeId = deps.resolveBusinessNodeId?.() ?? null
      if (!businessNodeId) {
        row.phase = 'failed'
        row.errorMessage = '当前素材库还没有可挂载的业务节点，未开始上传'
        return
      }

      const result = await uploader.upload(file, {
        businessNodeId,
        signal: controller.signal,
        onProgress: (detail) => {
          row.phase = detail.phase
          row.note = detail.note
          if (typeof detail.loadedBytes === 'number') {
            row.loadedBytes = detail.loadedBytes
          }
        },
      })
      row.verifiedSource = result.verifiedSource
      row.assetId = result.asset?.asset_id
      row.assetVersionId = result.asset?.current_version_id ?? undefined
      row.intentId = undefined
      if (result.asset) {
        void startParse(row, result.asset.current_version_id ?? undefined)
      }
    } catch (error) {
      if (error instanceof DuplicateAssetError) {
        // 素材已存在（同节点同内容指纹）：不是失败，也不该重试登记
        row.phase = 'duplicate'
        row.intentId = undefined
        row.note = '该文件内容与该节点下已有素材相同，未重复创建；已有素材保持不变'
        row.errorMessage = undefined
      } else if (error instanceof AssetRegistrationError) {
        // 字节与清单都成功，只有主档没登记：保留 intent 供「只重试登记」
        row.intentId = error.intentId
        row.phase = 'register-failed'
        row.errorMessage = describeUploadError(error)
      } else {
        row.phase = error instanceof UploadRejectedError ? 'rejected' : 'failed'
        row.errorMessage = describeUploadError(error)
      }
    } finally {
      inflight.delete(row.id)
    }
  }

  /**
   * 登记成功后**自动提交解析**（`AS-16`）并轮询 `AI-03` 直到终态。
   *
   * 为什么必须在登记后立刻发：`AS-40` 只建主档，不创建解析任务；
   * 之前队列停在 `awaiting-parse`，没有任何调用方去发 `AS-16`，
   * 素材永远停在 `pending`（界面写着「解析中」却什么也没发生）。
   * 这里不阻塞上传队列：解析异步跑，下一个文件继续传。
   */
  async function startParse(row: UploadRow, versionId: string | undefined): Promise<void> {
    if (!versionId) {
      row.phase = 'parse-failed'
      row.errorMessage = '素材没有登记版本，无法提交 AI 解析'
      return
    }
    const controller = new AbortController()
    parseControllers.get(row.id)?.abort()
    parseControllers.set(row.id, controller)
    row.phase = 'ingesting'
    row.errorMessage = undefined
    row.note = undefined
    row.parseProgress = 0
    row.parseStage = undefined
    try {
      const commandId = row.parseCommandId ?? newIdempotencyKey()
      row.parseCommandId = commandId
      const accepted = await deps.api.post<IngestAcceptedView>(
        UPLOAD_ENDPOINTS.ingest,
        { asset_version_id: versionId },
        { idempotencyKey: commandId, signal: controller.signal },
      )
      if (controller.signal.aborted) {
        return
      }
      row.parseTaskId = accepted.task_id
      row.parseStage = accepted.status
      row.phase = 'parsing'
      await pollParse(row, accepted.task_id, controller.signal)
    } catch (error) {
      if (controller.signal.aborted || (error instanceof ApiError && error.kind === 'abort')) {
        return
      }
      row.phase = 'parse-failed'
      row.errorMessage =
        error instanceof ApiError
          ? `${error.message}${error.code ? `（${error.code}）` : ''}`
          : '提交 AI 解析失败，请稍后重试'
      if (row.assetId) {
        deps.onParseSettled?.(row.assetId)
      }
    } finally {
      if (parseControllers.get(row.id) === controller) {
        parseControllers.delete(row.id)
      }
    }
  }

  async function pollParse(row: UploadRow, taskId: string, signal: AbortSignal): Promise<void> {
    const get = deps.api.get
    if (!get) {
      // 没有 GET 能力（裁剪过的调用方）就只提交不轮询，不伪报完成
      row.note = '已提交 AI 解析，当前客户端无法查询进度，请稍后在素材列表查看'
      return
    }
    const interval = deps.parsePollIntervalMs ?? DEFAULT_PARSE_POLL_INTERVAL_MS
    const maxMs = deps.parseMaxPollMs ?? DEFAULT_PARSE_MAX_POLL_MS
    const startedAt = Date.now()
    for (;;) {
      const view = await get<ParseTaskStatusView>(UPLOAD_ENDPOINTS.task(taskId), { signal })
      if (typeof view.progress === 'number') {
        row.parseProgress = view.progress
      }
      if (view.stage) {
        row.parseStage = view.stage
      }
      if (view.status === 'ready') {
        row.phase = 'parsed'
        row.parseProgress = 100
        row.parseStage = view.stage || 'done'
        row.errorMessage = undefined
        if (row.assetId) {
          deps.onParseSettled?.(row.assetId)
        }
        return
      }
      if (view.status === 'failed') {
        row.phase = 'parse-failed'
        row.errorMessage = parseFailureMessage(view)
        if (row.assetId) {
          deps.onParseSettled?.(row.assetId)
        }
        return
      }
      if (Date.now() - startedAt >= maxMs) {
        // 超时不是失败：任务可能仍在跑，停止轮询并让用户稍后在列表查看
        row.note = '解析耗时较长，已停止自动刷新；可稍后在「解析任务列表」查看结果'
        return
      }
      await waitWithAbort(interval, signal)
    }
  }

  /** 只重发 `AS-40`：复用已完成的上传意图，不重传一个字节。 */
  async function registerOnly(item: PendingItem, intentId: string): Promise<void> {
    const { row } = item
    const businessNodeId = deps.resolveBusinessNodeId?.() ?? null
    if (!businessNodeId) {
      row.phase = 'failed'
      row.errorMessage = '当前素材库还没有可挂载的业务节点，无法登记素材'
      return
    }
    row.phase = 'registering'
    row.note = undefined
    try {
      const asset = await uploader.registerAsset(intentId, {
        businessNodeId,
        mime: row.mime ?? null,
        signal: item.controller.signal,
      })
      row.assetId = asset.asset_id
      row.assetVersionId = asset.current_version_id ?? undefined
      row.intentId = undefined
      row.errorMessage = undefined
      row.phase = 'awaiting-parse'
      void startParse(row, asset.current_version_id ?? undefined)
    } catch (error) {
      if (error instanceof DuplicateAssetError) {
        row.phase = 'duplicate'
        row.intentId = undefined
        row.note = '该文件内容与该节点下已有素材相同，未重复创建；已有素材保持不变'
        row.errorMessage = undefined
        return
      }
      row.phase = error instanceof AssetRegistrationError ? 'register-failed' : 'failed'
      row.errorMessage = describeUploadError(error)
      if (error instanceof AssetRegistrationError) {
        row.intentId = error.intentId
      }
    }
  }

  /**
   * 重试：
   * - 若上一次**字节已上传、只差登记**（`intentId` 还在）→ 只重发 `AS-40`；
   * - 否则整条流程重跑（重新申请 intent），不复用上一轮的 pending 清单。
   */
  function retry(id: string): void {
    const row = rows.find((candidate) => candidate.id === id)
    if (!row) {
      return
    }
    // 解析失败只需重发 `AS-16`：字节与主档都在，不必重传文件；
    // 换新的幂等键才会建新任务（复用旧键只会拿回原来那份失败回执）。
    if (row.phase === 'parse-failed' && row.assetVersionId) {
      row.attempt += 1
      row.errorMessage = undefined
      row.note = undefined
      row.parseCommandId = undefined
      row.parseTaskId = undefined
      row.parseProgress = 0
      row.parseStage = undefined
      void startParse(row, row.assetVersionId)
      return
    }
    const file = filesById.get(id)
    if (!file) {
      row.phase = 'failed'
      row.errorMessage = '请重新选择文件后再上传'
      return
    }
    row.attempt += 1
    row.phase = 'validating'
    row.loadedBytes = 0
    row.errorMessage = undefined
    row.note = undefined
    const registrationOnly = row.intentId ? { intentId: row.intentId } : undefined
    pending.push({ row, file, controller: new AbortController(), ...(registrationOnly ? { registrationOnly } : {}) })
    void drain()
  }

  function remove(id: string): void {
    parseControllers.get(id)?.abort()
    parseControllers.delete(id)
    const index = rows.findIndex((candidate) => candidate.id === id)
    if (index >= 0) {
      rows.splice(index, 1)
    }
    filesById.delete(id)
  }

  function clearFinished(): void {
    for (let index = rows.length - 1; index >= 0; index -= 1) {
      const row = rows[index]
      if (row && TERMINAL_PHASES.includes(row.phase)) {
        filesById.delete(row.id)
        rows.splice(index, 1)
      }
    }
  }

  /** 离开页面/切范围时中断：中止 HTTP 不等于取消服务端后续处理。 */
  function cancelAll(): void {
    for (const item of pending.splice(0)) {
      item.controller.abort()
    }
    for (const controller of inflight.values()) {
      controller.abort()
    }
    for (const controller of parseControllers.values()) {
      controller.abort()
    }
    parseControllers.clear()
  }

  return {
    rows,
    running,
    activeCount,
    hasFinished,
    createdAssetIds,
    addFiles,
    retry,
    remove,
    clearFinished,
    cancelAll,
  }
}
