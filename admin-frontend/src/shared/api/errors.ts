/**
 * 错误信封解析与「管理端专属」判定（`03` §19 + `admin_deps.py` 顶部表格）。
 *
 * 三条原则：
 * 1. 分支判断看 `error` 系统码 + `data.reason`，**不看 HTTP 状态、不解析 message 文案**。
 * 2. `AUTH_REALM_MISMATCH` 必须单独识别：它不是「掉线」，是「你拿客户会话来管理端」。
 *    混成普通 401，用户会去重登客户账号然后继续被拒，永远找不到原因。
 * 3. 未知码统一兜底文案，绝不展示 provider 原文。
 */

import { CODE_DEPENDENCY_UNAVAILABLE, REASON } from './types'
import type { ApiErrorCode, ApiErrorData, ApiErrorEnvelope, ApiFieldError } from './types'

export const UNKNOWN_ERROR_MESSAGE = '请求未完成，请提供追踪编号联系支持'

/** 系统码 → 管理端默认提示（`03` §19 管理端默认提示列）。 */
const DEFAULT_MESSAGE_BY_CODE: Record<string, string> = {
  E0001: '请检查输入',
  E0002: '后台会话已失效，请重新登录',
  E0003: '当前岗位无权执行该操作',
  E0004: '目标不存在或当前不可访问',
  E0005: '当前状态不允许此操作',
  E0006: '操作未完成，请稍后核对',
  E0007: '相关服务暂不可用',
  E0008: '操作较频繁，请稍后再试',
  E0009: '数据已变化，请刷新核对',
  E0010: '本次请求标识与原内容不一致',
  E0011: '此能力的策略或定价尚未开通',
}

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

/** 统一异常类型：UI 只认这一个。 */
export class ApiError extends Error {
  readonly kind: ApiFailureKind
  readonly httpStatus: number
  readonly code: ApiErrorCode
  readonly traceId: string
  readonly data: ApiErrorData
  override readonly cause?: unknown

  constructor(init: ApiErrorInit) {
    const code = init.code ?? 'NETWORK'
    super(init.message ?? DEFAULT_MESSAGE_BY_CODE[code] ?? UNKNOWN_ERROR_MESSAGE)
    this.name = 'ApiError'
    this.kind = init.kind
    this.httpStatus = init.httpStatus ?? 0
    this.code = code
    this.traceId = init.traceId ?? ''
    this.data = init.data ?? {}
    this.cause = init.cause
  }

  get reason(): string | undefined {
    return this.data.reason
  }

  get fieldErrors(): ApiFieldError[] {
    return this.data.field_errors ?? []
  }

  get retryAfterSeconds(): number | undefined {
    return this.data.retry_after_seconds
  }

  /** 任何 401 都算「会话不可用」——但「为什么不可用」要看 reason，见下两个 getter。 */
  get isUnauthenticated(): boolean {
    return this.code === 'E0002' || this.httpStatus === 401
  }

  /** 客户会话被送到 console：**不要让用户去重登客户账号**，要说明这是管理端。 */
  get isRealmMismatch(): boolean {
    return this.reason === REASON.authRealmMismatch
  }

  /** 岗位已变更 / 会话过期 / 从未登录：需要重新走 OIDC。 */
  get isSessionExpired(): boolean {
    return this.reason === REASON.authSessionExpired
  }

  get isForbidden(): boolean {
    return this.code === 'E0003' || this.httpStatus === 403
  }

  get isCsrfInvalid(): boolean {
    return this.reason === REASON.authCsrfInvalid
  }

  /** MFA 超过 5 分钟：审批人要重新 step-up（`31` §18.2），文案见 reason 判定。 */
  get mfaRequired(): boolean {
    return this.reason === REASON.authMfaRequired
  }

  get approverReauthRequired(): boolean {
    return this.reason === REASON.approverReauthRequired
  }

  /** 「后端功能未接线」：MG-01/02、MG-12 的 503 都长这样，**不是**前端缺陷。 */
  get isNotImplemented(): boolean {
    return this.reason === REASON.notImplemented || this.code === CODE_DEPENDENCY_UNAVAILABLE
  }
}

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

/** 只允许「已登记的纯读」+ E0007 + 瞬时网络故障各重试一次（`03` §19）。 */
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

/**
 * 把后端 `data.reason` 翻成「该找谁做什么」的提示。
 *
 * 为什么要这一层：403/409 在这里有五种来源（`admin_deps.py` 表格），
 * 一刀切「权限不足」会让用户去求错人（比如让审批人重验 MFA，
 * 实际是申请人自己超窗），或者以为系统坏了（`OPERATION_CHANGED` 其实是
 * 参数被改过，重新查看即可）。
 */
export function describeAdminError(error: ApiError): string {
  switch (error.reason) {
    case REASON.authSessionExpired:
      return '后台会话已过期，请重新通过平台单点登录进入'
    case REASON.authRealmMismatch:
      return '这是管理端：客户会话在这里无效，请使用平台工作人员身份登录'
    case REASON.authScopeMissing:
      return '当前平台岗位没有这项权限；需要时请由管理员调整岗位'
    case REASON.authCsrfInvalid:
      return '写操作凭据缺失或失效，请重新登录后重试（刷新可恢复则不重复登录）'
    case REASON.authMfaRequired:
      return '本次操作需 5 分钟内的 MFA，请由**你**先完成重新验证'
    case REASON.approverReauthRequired:
      return '审批需 5 分钟内的 MFA，请由**审批人**重新验证后再批准'
    case REASON.authSelfApprovalDenied:
      return '不能审批自己发起的操作，需由另一位有资格的人员批准'
    case REASON.operationChanged:
      return '参数已变化，请重新查看最新内容后再审批'
    case REASON.revisionConflict:
      return '数据已被他人修改，请刷新后重试'
    case REASON.cursorExpired:
      return '分页游标已失效或过滤条件变了，请从第一页重新加载'
    case REASON.notImplemented:
      return '该能力尚未接线（后端明确拒绝，未产生任何副作用）'
    case REASON.idempotencyKeyHashMismatch:
      return '同一幂等键提交了不同内容；请保留原记录，不要重复提交'
    default:
      return error.message
  }
}
