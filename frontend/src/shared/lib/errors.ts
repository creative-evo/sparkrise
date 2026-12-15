/**
 * 面向用户的错误文案（**唯一出口**）。
 *
 * 硬规则：页面上不出现错误码（`E0005`）、`reason=…`、英文枚举
 * （`AUTH_SCOPE_MISSING`）与追踪编号（uuid）。用户看得懂的只有两点：
 * 1. 后端受审过的中文 `message`（`ApiError.message` 已经过滤过技术文案）
 * 2. 拿不到可读 message 时，用 `errorCodeLabel` 的中文解释兜底
 *
 * 原始码与 trace_id 仍在 `ApiError` 上，需要排查时由调用方写进
 * `data-*` 属性或 `console`，不进正文。
 */
import { ApiError, UNKNOWN_ERROR_MESSAGE } from '@/shared/api/errors'

import { UNKNOWN_ERROR_LABEL, errorCodeLabel } from './errorLabels'

/** 兜底文案：既没有可读 message，也没有可识别的码。 */
export const DEFAULT_USER_ERROR_TEXT = '操作未完成，请稍后重试'

export function userErrorText(error: unknown, fallback: string = DEFAULT_USER_ERROR_TEXT): string {
  if (error instanceof ApiError) {
    const message = error.message.trim()
    if (message && message !== UNKNOWN_ERROR_MESSAGE) {
      return message
    }
    const label = errorCodeLabel(error.code)
    return label === UNKNOWN_ERROR_LABEL ? fallback : label
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message
  }
  return fallback
}
