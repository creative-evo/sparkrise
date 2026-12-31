/**
 * 输入与跳转校验（都在前端做**体验层**校验；授权一律由后端逐请求判定）。
 */

/** 只接受站内绝对路径：必须以单个 `/` 开头，禁止 `//host` 与协议。 */
export function isSafeReturnPath(value: unknown): value is string {
  if (typeof value !== 'string' || value.length === 0) {
    return false
  }
  if (!value.startsWith('/') || value.startsWith('//')) {
    return false
  }
  // 反斜杠在部分浏览器会被当作 `//`，一律拒绝
  if (value.includes('\\')) {
    return false
  }
  return !/^\/\s*(javascript|data):/i.test(value)
}

/**
 * 登录后回跳地址（P-022「returnTo 安全校验」）。
 * 非法值退回 `/home`——不能因为一个 query 参数把人送去外站。
 */
export function sanitizeReturnTo(value: unknown, fallback = '/home'): string {
  if (!isSafeReturnPath(value)) {
    return fallback
  }
  if (value === '/login' || value.startsWith('/login?')) {
    return fallback
  }
  return value
}

export interface FieldIssue {
  field: string
  message: string
}

/** 登录表单的最小校验：只挡明显空值，口令规则由后端判定。 */
export function validateLoginForm(input: { accountName: string; password: string }): FieldIssue[] {
  const issues: FieldIssue[] = []
  if (input.accountName.trim() === '') {
    issues.push({ field: 'accountName', message: '请输入账号' })
  }
  if (input.password === '') {
    issues.push({ field: 'password', message: '请输入口令' })
  }
  return issues
}
