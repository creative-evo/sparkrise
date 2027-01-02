/**
 * 私有直传的**编排层**：intent → PUT 到对象存储 → completion（三步）。
 *
 * ## 为什么不能合并成「一次 POST 上传」
 *
 * `23` §5 与 `05` §5 要的是私有直传：后端只签一个短地址（10 分钟 TTL），
 * 字节流不经过 web 进程。50MB 素材同时传 10 个会把后端内存和带宽打满，
 * 所以第二步必须由浏览器**直接**发给对象存储——这也解释了为什么这一步
 * 不走 `shared/api/client.ts`：目标不是后端 API，带不了会话 Cookie/CSRF，
 * 也不需要 `context_epoch` 守卫。
 *
 * ## 三步各自的语义（不能互相代替）
 *
 * 1. `POST /upload-intents` → 拿到 pending 清单 + 签名地址。
 *    这一步**已经**在服务端校验了 MIME/大小并登记了 sha256，
 *    所以「文件不合规」应该在这里就被拒，而不是传到一半。
 * 2. `PUT upload_url` → 只表示**字节到了对象存储**。
 * 3. `POST .../completion` → 服务端 `head_object` 比对大小后 202 受理。
 * 4. `POST /assets`（`AS-40`）→ 登记素材主档，`asset_id` 在这一步才诞生。
 *
 * **202 不等于已解析**：完成上传只把清单 pending → active，
 * 解析/索引要显式接单（`AS-16`），状态得另查后端。所以本模块产出的
 * 最终状态叫 `awaiting-parse`，不叫 done/success。
 *
 * ## 为什么必须有第 4 步（`AS-40`）
 *
 * 前三步做完，字节在对象存储里、清单是 active，但 `asset_asset` 表里
 * **没有行**——素材库列表读的是那张表，所以「上传成功但素材永远不出现」。
 * `AS-40` 只收 `upload_intent_id`：`file_key` / `sha256` / `size_bytes`
 * 全部由服务端从清单取，客户端不能自报（否则指纹去重与审计都失效）。
 *
 * 也因此这一步**失败时的语义不同于上传失败**：字节确实到了对象存储，
 * 只是主档没登记。UI 必须分开说，重试也只需要重试这一步
 * （`registerAsset()`，复用同一个 intent，不重新传字节）。
 *
 * ## 签名过期为什么「重新申请」而不是「复用旧 URL」
 *
 * 签名里签进了 `content-type` 与 `content-length`（`S3ObjectStorage.presign_put`），
 * 且对象存储没有「续期」接口。过期后旧 URL 只会 403：
 * - 拿它重试 = 必然失败；
 * - 改 URL 参数 = 签名失配，同样 403。
 * 所以唯一正解是**重新申请一个 intent**（新 `object_key`），整段重传一次——
 * 也因此旧 intent 从此作废，不能把它的 `object_id` 拿去做 completion。
 */

import type { ApiClient } from '@/shared/api/client'
import { ApiError } from '@/shared/api/errors'
import { newIdempotencyKey } from '@/shared/api/idempotency'
import type { AssetView, UploadCompletionView, UploadIntentView } from '@/shared/api/types'

import { sha256Hex, validateUploadFile } from './validate'

/** 每次上传（单文件）当前在做什么。UI 只照它显示，不自己猜。 */
export type UploadPhase =
  | 'validating'
  | 'hashing'
  | 'requesting-intent'
  | 'uploading'
  | 'completing'
  | 'registering'
  | 'awaiting-parse'
  | 'ingesting'
  | 'parsing'
  | 'parsed'
  | 'parse-failed'
  | 'duplicate'
  | 'register-failed'
  | 'rejected'
  | 'failed'

export const UPLOAD_ENDPOINTS = {
  intents: '/api/v1/asset/upload-intents',
  completion: (intentId: string) =>
    `/api/v1/asset/upload-intents/${encodeURIComponent(intentId)}/completion`,
  /** `AS-40`：首次登记素材主档（201；同 intent 重放 200 原档）。 */
  assets: '/api/v1/asset/assets',
  /** `AS-16`：素材入库接单（202）；登记主档后由队列自动提交解析。 */
  ingest: '/api/v1/ai/assets/ingest',
  /** `AI-03`：解析任务状态（轮询）。 */
  task: (taskId: string) => `/api/v1/ai/tasks/${encodeURIComponent(taskId)}`,
} as const

/**
 * 由 MIME 推导素材类型（不硬编码 `image`）。
 *
 * 后端 `asset_asset.asset_type` 是裸字符串，取值约定见列表筛选
 * （`image` / `video` / `audio` / `document`）。所有非媒体类型
 * （csv/json/pdf/zip/xlsx）统一是 `document`。
 */
export function deriveAssetType(mime: string | null | undefined): string {
  const value = (mime ?? '').toLowerCase()
  if (value.startsWith('image/')) {
    return 'image'
  }
  if (value.startsWith('video/')) {
    return 'video'
  }
  if (value.startsWith('audio/')) {
    return 'audio'
  }
  return 'document'
}

/** 对象存储直传的最小接口（便于测试替换；默认实现是 XHR）。 */
export interface PutObjectRequest {
  url: string
  body: Blob
  contentType: string
  /**
   * 66 §17.1/§17.2：服务端返回的必带请求头（OSS 签入的 Content-Type、
   * `x-oss-forbid-overwrite` 等）。缺任何一项都会签名失配。
   */
  requiredHeaders?: Record<string, string> | undefined
  signal?: AbortSignal | undefined
  onProgress?: ((loadedBytes: number) => void) | undefined
}

export interface PutObjectOutcome {
  /** 存储返回的 ETag（可能为空：CORS 未暴露时读不到）。 */
  etag: string | null
  /** 对象版本标识（S3 的 `x-amz-version-id`），退化时用 ETag。 */
  objectVersion: string | null
}

export type PutObjectFn = (request: PutObjectRequest) => Promise<PutObjectOutcome>

/** 直传失败：`status === 0` 表示网络层失败，403/400 通常就是签名过期/失配。 */
export class ObjectPutError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ObjectPutError'
    this.status = status
  }
}

/**
 * 默认直传实现：用 `XMLHttpRequest` 而不是 `fetch`。
 *
 * 唯一原因是**进度**：`fetch` 没有上传进度事件，而 `23` §5 要求
 * 「每文件跟踪进度，进度只表示已传字节」。用 fetch 只能显示 0 → 100%
 * 的假动画，那是把「不知道」画成「在传」，比不显示更糟。
 *
 * 不用 `fetch` + 流式 body 的另一个原因是签名：预签名把
 * `content-length` 签进了 URL，流式上传会变成 chunked 编码、不带长度，
 * 必然 403。XHR 传 Blob 时浏览器自己带上精确 Content-Length。
 */
export const putObjectViaXhr: PutObjectFn = (request) =>
  new Promise<PutObjectOutcome>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open('PUT', request.url, true)
    // 类型必须与签名时一致，否则存储侧签名失配
    xhr.setRequestHeader('Content-Type', request.contentType)
    // 服务端签入的必带头（如 x-oss-forbid-overwrite）——原样带回，缺一项即 403
    for (const [name, value] of Object.entries(request.requiredHeaders ?? {})) {
      // Content-Type 上面已设（且值相同），避免重复 set 造成浏览器拒绝
      if (name.toLowerCase() === 'content-type') continue
      xhr.setRequestHeader(name, value)
    }

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        request.onProgress?.(event.loaded)
      }
    }

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        const etag = stripQuotes(xhr.getResponseHeader('ETag'))
        // 版本标识优先 x-amz-version-id；没有就退 ETag（未开版本控制的桶）
        const versionId = xhr.getResponseHeader('x-oss-version-id') ?? xhr.getResponseHeader('x-amz-version-id')
        resolve({ etag, objectVersion: versionId })
        return
      }
      reject(new ObjectPutError(xhr.status, `直传失败（HTTP ${xhr.status}）`))
    }
    xhr.onerror = () => reject(new ObjectPutError(0, '网络异常，上传中断'))
    xhr.onabort = () => reject(new ObjectPutError(0, '上传已取消'))

    if (request.signal) {
      if (request.signal.aborted) {
        reject(new ObjectPutError(0, '上传已取消'))
        return
      }
      request.signal.addEventListener('abort', () => xhr.abort(), { once: true })
    }

    xhr.send(request.body)
  })

export interface UploadProgressDetail {
  phase: UploadPhase
  /** 本阶段给用户看的补充说明（如「上传链接已过期，正在重新获取」）。 */
  note?: string
  loadedBytes?: number
}

export interface UploadAssetOptions {
  /** 用途码（后端 `purpose`，1~64 字符）。素材上传固定 `asset`。 */
  purpose?: string
  /** 显式指定素材库；不传则由后端按会话范围解析。 */
  libraryId?: string | null
  /**
   * 素材挂在哪个业务节点（`AS-40` 必填）。
   *
   * **不传就不建主档**：`metric_import` 这类用途的文件有自己的业务表
   * （指标导入记录），它不该在素材库里凭空多一条素材。所以「建主档」
   * 由调用方显式给出挂载点来决定，而不是本模块猜一个节点。
   */
  businessNodeId?: string
  /** 素材类型覆盖；不传则由 MIME 推导（见 `deriveAssetType`）。 */
  assetType?: string
  signal?: AbortSignal | undefined
  onProgress?: ((detail: UploadProgressDetail) => void) | undefined
}

export interface UploadAssetResult {
  intent: UploadIntentView
  completion: UploadCompletionView
  /** 服务端校验依据（`head`/`unknown`），UI 要原样展示，不能假装都校验过。 */
  verifiedSource: string
  /**
   * `AS-40` 建出的素材主档；未指定 `businessNodeId`（不建主档）时为 `null`。
   * 列表要刷新出的就是这一条。
   */
  asset: AssetView | null
}

/** `AS-40` 请求体（后端 `extra="forbid"`：只发这些字段）。 */
export interface AssetCreateBody {
  upload_intent_id: string
  asset_type: string
  business_node_id: string
  command_id: string
}

export type CreateAssetFn = (
  body: AssetCreateBody,
  options: { signal?: AbortSignal | undefined },
) => Promise<AssetView>

export interface UploaderDeps {
  /** 后端请求一律走 client.ts（CSRF / epoch 守卫都在里面）。 */
  api: Pick<ApiClient, 'post'> & Partial<Pick<ApiClient, 'get'>>
  /** 直传实现，默认 XHR。 */
  putObject?: PutObjectFn
  /** 内容指纹，默认 WebCrypto。测试可替换以避免依赖真实 crypto。 */
  digest?: (file: Blob) => Promise<string>
  /** `AS-40` 建主档，默认走 `api.post`。测试可替换以断言请求体。 */
  createAsset?: CreateAssetFn
  /** 时钟（测试用）。 */
  now?: () => number
}

/** 签名剩余有效期小于这个值就当作「已过期」，避免一次注定 403 的请求。 */
const EXPIRY_SKEW_MS = 5_000

/** 签名过期后最多再申请几次。1 次足够：连续过期说明时钟/网络有系统性问题。 */
const MAX_SIGNATURE_RETRIES = 1

export interface RegisterAssetOptions {
  /** 素材挂在哪个业务节点（必填；从页面上下文取，不硬编码）。 */
  businessNodeId: string
  /** 素材类型覆盖；不传则按 `mime` 推导。 */
  assetType?: string
  /** 推导类型用的 MIME（仅在没给 `assetType` 时有用）。 */
  mime?: string | null
  signal?: AbortSignal | undefined
  onProgress?: ((detail: UploadProgressDetail) => void) | undefined
}

export interface AssetUploader {
  upload(file: File, options?: UploadAssetOptions): Promise<UploadAssetResult>
  /**
   * 只重试 `AS-40`（不重传字节）：字节已经在对象存储、清单已 active，
   * 复用同一个 `upload_intent_id` 是安全的——后端按清单 `file_key` 幂等。
   */
  registerAsset(intentId: string, options: RegisterAssetOptions): Promise<AssetView>
}

export function createAssetUploader(deps: UploaderDeps): AssetUploader {
  const putObject = deps.putObject ?? putObjectViaXhr
  const digest = deps.digest ?? sha256Hex
  const now = deps.now ?? (() => Date.now())

  const createAsset: CreateAssetFn =
    deps.createAsset ??
    ((body, options) =>
      deps.api.post<AssetView>(UPLOAD_ENDPOINTS.assets, body, {
        signal: options.signal,
        idempotencyKey: body.command_id,
      }))

  function report(options: UploadAssetOptions, detail: UploadProgressDetail): void {
    options.onProgress?.(detail)
  }

  /** 申请一个 intent。**每次都生成新的幂等键**：这是新的签名操作，不是重放旧的。 */
  async function requestIntent(
    file: File,
    mime: string,
    sha256: string,
    options: UploadAssetOptions,
  ): Promise<UploadIntentView> {
    report(options, { phase: 'requesting-intent' })
    return deps.api.post<UploadIntentView>(
      UPLOAD_ENDPOINTS.intents,
      {
        purpose: options.purpose ?? 'asset',
        mime,
        size_bytes: file.size,
        sha256,
      },
      {
        signal: options.signal,
        idempotencyKey: true,
        ...(options.libraryId ? { query: { library_id: options.libraryId } } : {}),
      },
    )
  }

  /**
   * `AS-40`：登记素材主档。**只发这一个请求**，不碰对象存储。
   *
   * 每次调用生成新的 `command_id`（同一次业务意图的重试由调用方复用同一
   * intent；后端按 `file_key` 幂等，重复调用返回 200 原档，不会产生副本）。
   */
  async function registerAsset(
    intentId: string,
    options: RegisterAssetOptions,
  ): Promise<AssetView> {
    const commandId = newIdempotencyKey()
    const body: AssetCreateBody = {
      upload_intent_id: intentId,
      asset_type: options.assetType ?? deriveAssetType(options.mime),
      business_node_id: options.businessNodeId,
      command_id: commandId,
    }
    try {
      return await createAsset(body, { signal: options.signal })
    } catch (error) {
      if (isDuplicateContent(error)) {
        // 同一节点下相同内容指纹已有素材（`uk_asset` 唯一键）。
        // 这不是失败：素材**已经存在**，只是没有（也不该）再建一条。
        throw new DuplicateAssetError(intentId, error)
      }
      // 字节已上传、清单已 active，这里失败只代表「主档没登记」——
      // 不能报成「上传失败」，否则用户会重传一遍字节（白等一遍）
      throw new AssetRegistrationError(intentId, error)
    }
  }

  async function upload(file: File, options: UploadAssetOptions = {}): Promise<UploadAssetResult> {
    // ---- 0. 本地先判一遍，避免白传（后端仍会再判，它是唯一真值）----
    report(options, { phase: 'validating' })
    const validation = validateUploadFile(file)
    if (!validation.ok || !validation.mime) {
      throw new UploadRejectedError(validation.message ?? '文件不符合上传要求')
    }
    const mime = validation.mime

    // ---- 1. 内容指纹：intent 申请时就要，不是 completion 时才要 ----
    report(options, { phase: 'hashing' })
    const sha256 = await digest(file)

    let intent = await requestIntent(file, mime, sha256, options)
    let put: PutObjectOutcome | null = null
    let signatureRetries = 0

    for (;;) {
      const expired = isExpired(intent, now())
      try {
        if (expired) {
          throw new ObjectPutError(403, '签名已过期')
        }
        report(options, { phase: 'uploading', loadedBytes: 0 })
        put = await putObject({
          url: intent.upload_url,
          body: file,
          contentType: intent.content_type,
          requiredHeaders: intent.required_headers ?? {},
          signal: options.signal,
          onProgress: (loadedBytes) => {
            if (loadedBytes > file.size) {
              return // 存储侧回报异常值时不把进度条画过头
            }
            report(options, { phase: 'uploading', loadedBytes })
          },
        })
        break
      } catch (error) {
        const retryable =
          (error instanceof ObjectPutError && error.status === 403) || expired
        if (!retryable || signatureRetries >= MAX_SIGNATURE_RETRIES) {
          throw error
        }
        signatureRetries += 1
        // 旧 URL 无法续期：重新申请新 intent（新 object_key），整段重传
        report(options, { phase: 'requesting-intent', note: '上传链接已过期，正在重新获取' })
        intent = await requestIntent(file, mime, sha256, options)
      }
    }

    // ---- 3. completion：服务端比对声明值 + 对象元数据，202 受理 ----
    report(options, { phase: 'completing', loadedBytes: file.size })
    let completion = await deps.api.post<UploadCompletionView>(
      UPLOAD_ENDPOINTS.completion(intent.intent_id ?? intent.upload_intent_id),
      {
        object_version: put?.objectVersion ?? null,
        object_etag: put?.etag ?? null,
      },
      { signal: options.signal, idempotencyKey: true },
    )

    if (completion.run_id) {
      const { status_url: url, run_id: runId } = completion
      if (!deps.api.get || !url || !/^\/api\/v1\/asset\/runs\/[a-zA-Z0-9_-]+$/.test(url)
        || !url.endsWith('/' + runId) || completion.owner_service !== 'asset') {
        throw new UploadRejectedError('验证任务地址无效')
      }
      for (let attempt = 0; attempt < 60; attempt++) {
        options.signal?.throwIfAborted()
        const state = await deps.api.get<{ run_id: string; terminal: boolean; status: string }>(
          url, { signal: options.signal },
        )
        if (state.run_id !== runId) throw new UploadRejectedError('验证任务不匹配')
        if (state.status === 'succeeded') {
          completion = { ...completion, status: 'ready', verified_source: 'content' }
          break
        }
        if (state.terminal) throw new UploadRejectedError('对象验证未通过')
        await new Promise(resolve => setTimeout(resolve, 1500))
      }
    }
    if (completion.status !== 'ready' || completion.upload_intent_id !== (intent.intent_id ?? intent.upload_intent_id)) {
      throw new UploadRejectedError('文件尚未通过服务端校验，暂不能登记素材')
    }
    // 到这里只能说「字节已确认到达、清单已 active」，解析要另查后端
    report(options, { phase: 'awaiting-parse', loadedBytes: file.size })

    // ---- 4. AS-40：登记素材主档（没有这一步，素材库列表永远是空的）----
    if (!options.businessNodeId) {
      // 未给挂载点 = 该用途不建素材主档（如指标导入有自己的业务表）
      return { intent, completion, verifiedSource: completion.verified_source ?? "unknown", asset: null }
    }

    report(options, { phase: 'registering', loadedBytes: file.size })
    const asset = await registerAsset(completion.upload_intent_id, {
      businessNodeId: options.businessNodeId,
      ...(options.assetType ? { assetType: options.assetType } : {}),
      mime: intent.content_type || mime,
      signal: options.signal,
    })

    report(options, { phase: 'awaiting-parse', loadedBytes: file.size })
    return { intent, completion, verifiedSource: completion.verified_source ?? "unknown", asset }
  }

  return { upload, registerAsset }
}

/** 本地校验拒绝（没发任何请求）。与网络/后端失败分开，UI 措辞不同。 */
export class UploadRejectedError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'UploadRejectedError'
  }
}

/**
 * 字节已上传、清单已 active，但 `AS-40` 建主档失败。
 *
 * 与「上传失败」是两件事：字节不用重传（重传只会多一个对象），
 * 重试策略是**只重试登记**（`registerAsset(intentId)`）。
 * 所以它单独成类，UI 文案也必须是「字节已上传但素材未登记」。
 */
export class AssetRegistrationError extends Error {
  /** 已完成的 upload intent id：只重试登记时要用它。 */
  readonly intentId: string
  /** 原始失败（`ApiError` / 网络异常），供日志用；不直接展示。 */
  readonly failureCause: unknown

  constructor(intentId: string, cause: unknown) {
    super(describeRegistrationCause(cause))
    this.name = 'AssetRegistrationError'
    this.intentId = intentId
    this.failureCause = cause
  }
}

/**
 * 「同节点同内容已存在」：后端唯一键 `(tenant, library, business_node_id, sha256)`
 * 冲突，`AS-40` 返回 409 `E0005 / UNIQUE_CONFLICT`。
 */
export function isDuplicateContent(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.reason === 'UNIQUE_CONFLICT' &&
    (error.httpStatus === 409 || error.code === 'E0005')
  )
}

/** 内容重复：素材已存在，不重复登记。**不是失败**，重试也没有意义。 */
export class DuplicateAssetError extends Error {
  readonly intentId: string

  constructor(intentId: string, cause: unknown) {
    super(
      cause instanceof ApiError && cause.message
        ? cause.message
        : '该业务节点下已存在相同内容的素材',
    )
    this.name = 'DuplicateAssetError'
    this.intentId = intentId
  }
}

function describeRegistrationCause(cause: unknown): string {
  if (cause instanceof ApiError) {
    return cause.message
  }
  if (cause instanceof Error && cause.message) {
    return cause.message
  }
  return '服务端未返回原因'
}

function isExpired(intent: UploadIntentView, nowMs: number): boolean {
  const expiresAt = Date.parse(intent.expires_at)
  if (Number.isNaN(expiresAt)) {
    return false // 时间戳解析不了就当没过期，让真实 PUT 去判定
  }
  return expiresAt - nowMs <= EXPIRY_SKEW_MS
}

function stripQuotes(value: string | null): string | null {
  if (!value) {
    return null
  }
  const trimmed = value.trim().replace(/^W\//, '').replace(/^"|"$/g, '')
  return trimmed === '' ? null : trimmed
}

/** 把任意异常转成面向用户的一句话；后端 message 是受审模板，可直接展示。 */
export function describeUploadError(error: unknown): string {
  if (error instanceof UploadRejectedError) {
    return error.message
  }
  if (error instanceof DuplicateAssetError) {
    // 素材已存在（不是失败）：措辞不能说「未登记」，否则用户会以为丢了
    return `内容与已有素材相同，未重复登记（${error.message}）`
  }
  if (error instanceof AssetRegistrationError) {
    // 措辞必须准确：字节确实上传成功了，失败的只是「登记主档」
    return `文件已上传，但素材未登记（${error.message}）；可只重试登记，不必重新上传`
  }
  if (error instanceof ObjectPutError) {
    return error.status === 403
      ? '上传链接已失效，请重试（会重新申请链接）'
      : error.message
  }
  if (error instanceof ApiError) {
    return error.message
  }
  return '上传未完成，请稍后重试'
}
