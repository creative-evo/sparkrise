/**
 * 日期工具：后端时间是 ISO-8601 字符串（UTC 带偏移）。
 *
 * 约定：**展示层才做本地化**，比较/计算一律用 `Date`。
 * 不引入 dayjs 之外的依赖（FE-01 用原生 Intl，避免为一个格式化拉库）。
 */

/** 解析后端 ISO 时间；无法解析返回 null，不抛（页面按「未知」处理）。 */
export function parseIso(value: string | null | undefined): Date | null {
  if (!value) {
    return null
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

/** 本地时区展示，如 `2026-12-11 09:30`。 */
export function formatDateTime(value: string | null | undefined): string {
  const date = parseIso(value)
  if (!date) {
    return '—'
  }
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

/** 剩余时间的人类可读描述（会话到期倒计时用）。 */
export function humanizeUntil(value: string | null | undefined, now: Date = new Date()): string {
  const date = parseIso(value)
  if (!date) {
    return '未知'
  }
  const diffMs = date.getTime() - now.getTime()
  if (diffMs <= 0) {
    return '已过期'
  }
  const minutes = Math.floor(diffMs / 60000)
  if (minutes < 1) {
    return '不足 1 分钟'
  }
  if (minutes < 60) {
    return `${minutes} 分钟`
  }
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分钟`
}
