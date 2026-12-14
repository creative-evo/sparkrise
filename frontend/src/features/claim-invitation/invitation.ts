/**
 * 邀请领取的纯逻辑（读 fragment / 清地址 / 口令前端预校验）。
 *
 * ## 为什么 token 必须「读进内存 + 立刻 replaceState」
 *
 * `23` §12 原文：「token 从 **fragment** 读入内存后立即 `replaceState` 清地址，
 * 禁止分析 SDK/日志/持久草稿收集」。理由有三层：
 *
 * 1. **地址栏就是截图/录屏/共享链接**：邀请 token 一次性、等同于「领取权」，
 *    留在 `location.hash` 里就意味着任何贴截图、转发当前 URL 的动作都在泄密。
 * 2. **浏览器历史会长期保存它**：用户点过、前进后退能翻出来，密码管理器与
 *    部分浏览器还会把含 fragment 的地址写进自己的记录。
 * 3. **前端库会顺手收集它**：任何分析 SDK 默认上报 `location.href`；把
 *    token 从地址里清掉，是唯一不依赖「所有 SDK 都配置正确」的防线。
 *
 * 所以顺序是**先读、再清、后渲染**，中间不允许 `await`（`capture()` 在
 * `<script setup>` 顶层同步调用）。
 *
 * 而 `#` 而不是 `?` 也同样是这个原因：fragment 不会进入 HTTP 请求行，
 * 不会落到服务器访问日志（`23` §12 的「禁止日志收集」）。
 *
 * ## 为什么清完之后还要留一份内存副本
 *
 * 「既有账号未登录」时服务端回 `requires_login=true`，用户得去登录再回来。
 * 地址里的 token 已经被我们自己清掉了，如果内存里也不留，用户回来就只能
 * 重新要一条邀请链接。所以这里保留一个**模块级变量**：只活在当前 JS 上下文，
 * 刷新即失（也就等于「用户刷新就等于放弃这条链接」，符合一次性凭证的直觉），
 * 绝不写 `localStorage`/`sessionStorage`/草稿。
 */

/** fragment 里可能出现的 token 键名（后端只认 `token`，其余为兼容旧链接格式）。 */
const TOKEN_KEYS = ['token', 'invite_token'] as const

/** 口令长度边界：与 `password_service.py` 的 MIN/MAX_PASSWORD_LENGTH 保持一致。 */
export const MIN_PASSWORD_LENGTH = 12
export const MAX_PASSWORD_LENGTH = 128

/**
 * 从 `location.hash` 取 token。
 *
 * 支持两种形状：`#token=xxx`（含 `&` 分隔的其他参数）与裸 `#xxx`。
 * 不认识就返回 `null`——**不猜**，猜错会拿一个坏 token 去打接口，
 * 用户看到的是「邀请不存在」，反而更难排查。
 */
export function readInvitationToken(hash: string): string | null {
  const raw = (hash ?? '').replace(/^#/, '')
  if (!raw) {
    return null
  }
  const params = new URLSearchParams(raw)
  for (const key of TOKEN_KEYS) {
    const value = params.get(key)
    if (value && value.trim()) {
      return value.trim()
    }
  }
  // 裸值形式：整段 hash 就是 token（没有 `=` 才可能，否则当成无法识别的参数串）
  if (!raw.includes('=')) {
    const bare = decodeURIComponent(raw).trim()
    return bare.length >= 16 ? bare : null
  }
  return null
}

/**
 * 把 token 从地址栏与当前历史项里抹掉。
 *
 * 必须保留 `history.state`：vue-router 把自己的状态（back/forward/scroll）
 * 放在里面，传 `null` 会让「后退」丢掉位置信息，甚至让守卫拿到空 state。
 */
export function stripFragmentFromAddress(): void {
  if (typeof window === 'undefined' || !window.history?.replaceState) {
    return
  }
  const { pathname, search } = window.location
  window.history.replaceState(window.history.state, '', `${pathname}${search}`)
}

/** 模块级内存副本（不落任何持久存储）。 */
let pendingToken: string | null = null

export function rememberInvitationToken(token: string | null): void {
  pendingToken = token
}

export function getPendingInvitationToken(): string | null {
  return pendingToken
}

/** 领取成功后立刻丢弃：不留在内存里等下一次误用。 */
export function clearPendingInvitationToken(): void {
  pendingToken = null
}

/**
 * 一步到位：读 fragment → 记住 → 清地址。返回 token。
 *
 * `location.hash` 读不到时回落到内存副本（登录往返的场景）。
 */
export function captureInvitationToken(): string | null {
  const hash = typeof window === 'undefined' ? '' : window.location.hash
  const fromHash = readInvitationToken(hash)
  if (fromHash) {
    rememberInvitationToken(fromHash)
    stripFragmentFromAddress()
    return fromHash
  }
  return pendingToken
}

export interface PasswordIssue {
  field: 'password' | 'confirm'
  message: string
}

/** 新账号口令的前端预校验：只挡明显不合格，最终强度以后端为准。 */
export function validateNewPassword(password: string, confirm: string): PasswordIssue[] {
  const issues: PasswordIssue[] = []
  if (password.length < MIN_PASSWORD_LENGTH) {
    issues.push({ field: 'password', message: `口令至少 ${MIN_PASSWORD_LENGTH} 位` })
  }
  if (password.length > MAX_PASSWORD_LENGTH) {
    issues.push({ field: 'password', message: `口令最多 ${MAX_PASSWORD_LENGTH} 位` })
  }
  if (password !== confirm) {
    issues.push({ field: 'confirm', message: '两次输入的口令不一致' })
  }
  return issues
}
