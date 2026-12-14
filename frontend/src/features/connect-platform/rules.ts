/**
 * 平台展示与「能不能选」的纯函数（可单测，不碰网络）。
 *
 * 两个刻意的设计：
 * 1. **平台名字只用于展示**。授权判断走后端返回的 `auth_status`，不靠
 *    「这个平台我们有枚举」来推断——后端 `PLATFORMS` 增加一项时前端不该误判。
 * 2. **过期按时间算，不只看状态**：`auth_status='authorized'` 但 `auth_expire`
 *    已过，后端在 DS-03 会直接 422 拒发（`_ensure_schedulable`）。前端提前
 *    在同一把尺子上判，避免用户填完文案才被拒。
 */

import type { PlatformAccountView } from '@/shared/api/types'

/** 展示名（仅 UI 文案；授权与否由后端 `auth_status` 决定）。 */
export const PLATFORM_LABELS: Record<string, string> = {
  douyin: '抖音',
  xiaohongshu: '小红书',
  shipinhao: '视频号',
  bilibili: '哔哩哔哩',
  kuaishou: '快手',
  weibo: '微博',
  youtube: 'YouTube (中国境外)',
}

export function platformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform
}

/** 授权状态的中文说法：四种取值来自后端 `AUTH_STATUS`。 */
export function authStatusLabel(status: string): string {
  switch (status) {
    case 'authorized':
      return '已授权'
    case 'unauthorized':
      return '未授权'
    case 'expired':
      return '授权已过期'
    case 'revoked':
      return '已撤销授权'
    default:
      return `授权状态未知（${status}）`
  }
}

export interface Selectability {
  selectable: boolean
  /** 不可选的原因；可选时为 null */
  reason: string | null
}

/** 账号能否作为外发目标（与后端 `_ensure_schedulable` 同口径，外加时间判断）。 */
export function accountSelectability(
  account: PlatformAccountView,
  now: number = Date.now(),
): Selectability {
  if (account.auth_status === 'revoked') {
    return { selectable: false, reason: '该账号已撤销授权，不能外发' }
  }
  if (account.auth_status !== 'authorized') {
    return {
      selectable: false,
      reason: `授权状态为${authStatusLabel(account.auth_status)}，需要先完成授权`,
    }
  }
  if (account.auth_expire) {
    const expireAt = Date.parse(account.auth_expire)
    if (Number.isFinite(expireAt) && expireAt <= now) {
      return { selectable: false, reason: '授权已过期，需要先续期' }
    }
  }
  return { selectable: true, reason: null }
}
