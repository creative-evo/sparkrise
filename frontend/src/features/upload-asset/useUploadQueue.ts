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

import {
  AssetRegistrationError,
  createAssetUploader,
  describeUploadError,
  DuplicateAssetError,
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
}

export interface UploadQueueDeps {
  api: Pick<ApiClient, 'post'>
  putObject?: PutObjectFn
  digest?: (file: Blob) => Promise<string>
  createAsset?: CreateAssetFn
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
  'duplicate',
  'register-failed',
  'rejected',
  'failed',
]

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
      row.intentId = undefined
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
      row.intentId = undefined
      row.errorMessage = undefined
      row.phase = 'awaiting-parse'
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
    const file = filesById.get(id)
    if (!row) {
      return
    }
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
