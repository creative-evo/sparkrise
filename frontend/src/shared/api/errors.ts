/**
 * 错误信封解析与用户可读提示（`03` §19 表格）。
 *
 * 原则：
 * 1. 后端 `message` 是**受审模板**，可以直接展示；但**分支判断必须看 `error`
 *    字段**（11 个系统码），不看 HTTP 状态、不解析 message 文案。
 * 2. 未知码统一走兜底文案，绝不展示 provider 原文。
 * 3. 不提供「全局 retryable=true」——写/收费类请求绝不自动重试（`03` §19 结尾）。
 * 4. **内部校验原文不下发给用户**（本轮修复）：后端 `E0001` 的 `message`
 *    有时是给开发者看的（例如 `scope_kind=workspace 时 workspace_id 必填`、
 *    `非法 scope_kind ['tenant']`）。这类文案直接摊给用户既看不懂、又暴露了
 *    内部字段名。所以这里做**最小一层文案替换**：识别出“技术腔”的 message
 *    就换成该码的默认人话，原始 message 只留在 `developerMessage` 里供排查，
 *    `trace_id` 也仍然保留在异常对象上（不进页面正文）。
 */

import type { ApiErrorCode, ApiErrorData, ApiErrorEnvelope, ApiFieldError } from './types'

/**
 * 未知错误码时的兜底提示。
 *
 * 原先是「请求未完成，请提供追踪编号联系支持」，但页面上已经不展示追踪编号
 * （见 `shared/lib/errors.ts`）——让用户「提供」一个他看不到的东西只会更困惑。
 */
export const UNKNOWN_ERROR_MESSAGE = '请求未完成，请稍后重试或联系管理员'

/** 系统码 → 默认提示（`03` §19 客户/管理端默认提示列）。 */
const DEFAULT_MESSAGE_BY_CODE: Record<string, string> = {
  E0001: '提交的内容有字段不符合要求，请按提示核对后重试',
  E0002: '登录已失效，请重新登录',
  E0003: '无权执行该操作',
  E0004: '目标不存在或当前不可访问',
  E0005: '当前状态不允许此操作',
  E0006: '操作未完成，请稍后核对',
  E0007: '相关服务暂不可用',
  E0008: '操作较频繁，请稍后再试',
  E0009: '数据已变化，请刷新核对',
  E0010: '本次请求标识与原内容不一致',
  E0011: '此能力的策略或定价尚未开通',
}

/**
 * 判断一条后端 message 是不是「给开发者看的」。
 *
 * 命中任意一条即视为技术文案，替换成该码的默认提示：
 * - `key=value` 形式的参数说明（`scope_kind=workspace 时 …`）
 * - snake_case 标识符（`workspace_id`、`initial_points`）
 * - 内部异常/类型痕迹（`NoneType`、`KeyError(...)`、`E0001` 之外的堆栈词）
 *
 * 刻意**不**用过长的自然语言句子做判断：`E0001` 里合法的人话
 * （「库内已有同名素材」）必须原样展示，过度替换会把可用信息也洗掉。
 */
export function looksTechnicalMessage(message: string): boolean {
  const text = message.trim()
  if (!text) {
    return false
  }
  // key=value（含中文上下文的也算）
  if (/\b[a-z][a-z0-9_]*\s*=\s*[^\s，。]+/i.test(text)) {
    return true
  }
  // snake_case 标识符：至少一个下划线且两侧都是纯小写字母（内部字段名）。
  // 刻意不含数字——`ast_7e2…` / `nod_074…` / `ver_225…` 这类资源 ID 是
  // 用户可见标识，不该被当成内部字段名藏掉（BrandVault 报错原文会带这些 ID，
  // 需原样回显给用户去定位缺的是哪个素材 / 品牌）。
  if (/\b[a-z]+(?:_[a-z]+)+\b/.test(text)) {
    return true
  }
  // 内部类型/异常痕迹
  if (/\b(NoneType|KeyError|TypeError|ValueError|AttributeError|IntegrityError|Traceback)\b/.test(text)) {
    return true
  }
  return false
}

/** 该码的默认人话提示（未知码走兜底）。 */
function defaultMessageFor(code: ApiErrorCode | string): string {
  return DEFAULT_MESSAGE_BY_CODE[String(code)] ?? UNKNOWN_ERROR_MESSAGE
}

/**
 * 决定最终展示给用户的文案。
 *
 * - 5xx：一律兜底（服务端细节对用户无意义，且可能含内部信息）
 * - 有 message 且不含技术痕迹：原样使用（受审模板）
 * - 技术文案：换成该码的默认提示
 */
function resolveUserMessage(
  code: ApiErrorCode | string,
  httpStatus: number,
  message: string | undefined,
): string {
  if (httpStatus >= 500) {
    return UNKNOWN_ERROR_MESSAGE
  }
  const raw = message?.trim()
  if (!raw) {
    return defaultMessageFor(code)
  }
  if (looksTechnicalMessage(raw)) {
    return defaultMessageFor(code)
  }
  return raw
}

/** 网络层失败（没拿到信封）时的错误码，靠 `kind` 与后端错误码区分。 */
export type ApiFailureKind = 'http' | 'network' | 'abort' | 'parse'

export interface ApiErrorInit {
  kind: ApiFailureKind
  httpStatus?: number
  code?: ApiErrorCode
  message?: string
  traceId?: string
  data?: ApiErrorData
  cause?: unknown
}

/** 统一的前端异常类型：UI 只认这一个。 */
export class ApiError extends Error {
  readonly kind: ApiFailureKind
  readonly httpStatus: number
  readonly code: ApiErrorCode
  readonly traceId: string
  readonly data: ApiErrorData
  override readonly cause?: unknown
  /**
   * 后端原始 `message`（可能含内部字段名）。**不要渲染到界面**，
   * 只用于排查/日志；界面一律用 `message`（已过文案层）。
   */
  readonly developerMessage: string

  constructor(init: ApiErrorInit) {
    const code = init.code ?? 'NETWORK'
    const httpStatus = init.httpStatus ?? 0
    super(resolveUserMessage(code, httpStatus, init.message))
    this.name = 'ApiError'
    this.kind = init.kind
    this.httpStatus = httpStatus
    this.code = code
    this.traceId = init.traceId ?? ''
    this.data = init.data ?? {}
    this.cause = init.cause
    this.developerMessage = init.message ?? ''
  }

  /** 精确原因码（`data.reason`），可能为空。 */
  get reason(): string | undefined {
    return this.data.reason
  }

  get fieldErrors(): ApiFieldError[] {
    return this.data.field_errors ?? []
  }

  get retryAfterSeconds(): number | undefined {
    return this.data.retry_after_seconds
  }

  get isUnauthenticated(): boolean {
    return this.code === 'E0002' || this.httpStatus === 401
  }

  get isForbidden(): boolean {
    return this.code === 'E0003' || this.httpStatus === 403
  }
}

/** 把后端信封转成 `ApiError`。信封残缺也用同一兜底，不抛二次异常。 */
export function fromErrorEnvelope(body: unknown, httpStatus: number): ApiError {
  const envelope = body as Partial<ApiErrorEnvelope> | null | undefined
  // `03` §1：键名是 `code`。`error` 只作为滚动发布期的兼容回退。
  const code =
    typeof envelope?.code === 'string'
      ? envelope.code
      : typeof envelope?.error === 'string'
        ? envelope.error
        : undefined
  if (!envelope || typeof envelope !== 'object' || !code) {
    return new ApiError({
      kind: 'http',
      httpStatus,
      message: httpStatus >= 500 ? UNKNOWN_ERROR_MESSAGE : undefined,
    })
  }
  return new ApiError({
    kind: 'http',
    httpStatus,
    code,
    message: envelope.message || undefined,
    traceId: envelope.trace_id,
    data: envelope.data,
  })
}

/**
 * 是否允许「受控一次重取」（`03` §19：仅**已登记的纯读** + E0007 + 瞬时网络故障）。
 * 401/403/409/422 一律不重试。
 */
export function isRetryableReadError(error: unknown): boolean {
  if (!(error instanceof ApiError)) {
    return false
  }
  if (error.kind === 'network') {
    return true
  }
  return error.code === 'E0007'
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) {
    return error
  }
  return new ApiError({ kind: 'network', message: UNKNOWN_ERROR_MESSAGE, cause: error })
}
