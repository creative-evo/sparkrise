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
import { PLATFORM_CODES, platformDisplayName } from '@/shared/platforms/meta'

/**
 * 授权页专属文案：仅 YouTube 在授权流程里追加「(中国境外)」的合规提示，
 * 其余编码/名称一律取自 `shared/platforms/meta.ts`。
 */
const AUTH_PLATFORM_LABEL_OVERRIDES: Record<string, string> = {
  youtube: 'YouTube (中国境外)',
}

/**
 * 展示名（仅 UI 文案；授权与否由后端 `auth_status` 决定）。
 *
 * 键集合与顺序即授权对话框的平台选项顺序（`PLATFORM_CODES` 同上线前的手写表）。
 */
export const PLATFORM_LABELS: Record<string, string> = Object.fromEntries(
  PLATFORM_CODES.map((code) => [
    code,
    AUTH_PLATFORM_LABEL_OVERRIDES[code] ?? platformDisplayName(code),
  ]),
)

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

// ---------------------------------------------------------------------------
// 多账号（P-W1 / 63 §C2）：按平台分组、按 pa_id 定位
// ---------------------------------------------------------------------------

/**
 * 按平台分组**全部**账号（不再每个平台只保留首个账号）。
 *
 * 返回 `Record<platform, PlatformAccountView[]>`，组内保持后端返回顺序。
 * 账号选择、授权管理都按 `pa_id` 定位，平台只用于折叠分组。
 */
export function accountsByPlatform(
  accounts: PlatformAccountView[],
): Record<string, PlatformAccountView[]> {
  const out: Record<string, PlatformAccountView[]> = {}
  for (const account of accounts) {
    const key = account.platform
    if (!out[key]) {
      out[key] = []
    }
    out[key].push(account)
  }
  return out
}

/**
 * 平台账号标识脱敏（发布页列表用）。
 *
 * 保留首尾各 2 个字符（短标识保留首字符），中间用 `***` 代替；同一账号
 * 永远得到同一脱敏串，够用于「同平台两个账号区分」，但不把完整平台侧
 * 账号标识摊在列表页上。
 */
export function maskAccountId(value: string): string {
  const text = (value ?? '').trim()
  if (!text) {
    return '（未知账号）'
  }
  if (text.length <= 4) {
    return `${text.slice(0, 1)}***`
  }
  return `${text.slice(0, 2)}***${text.slice(-2)}`
}

/** 目标执行方式：自动提交（官方直连）/ 手机辅助（导出后在手机端发布）/ 仅导出。 */
export type DeliveryMethod = 'auto' | 'mobile' | 'export'

/**
 * 账号默认执行方式（前端展示/分流用，最终以服务端能力矩阵为准）。
 *
 * - 未授权/过期的账号不会被选中，按 `export` 兜底；
 * - 小红书当前无获批 JS SDK：走「手机辅助」（导出素材 + 手机端手动发布）；
 * - `api_available=true` 的平台账号 → 自动提交（DS-03）；
 * - 其余 → 仅导出（不自动外发）。
 */
export function accountDeliveryMethod(account: PlatformAccountView): DeliveryMethod {
  if (!accountSelectability(account).selectable) {
    return 'export'
  }
  if (account.platform === 'xiaohongshu') {
    return 'mobile'
  }
  if (account.api_available) {
    return 'auto'
  }
  return 'export'
}

/** 执行方式的中文说法（最终确认弹窗 / 账号行提示共用）。 */
export function deliveryMethodLabel(method: DeliveryMethod): string {
  switch (method) {
    case 'auto':
      return '自动提交'
    case 'mobile':
      return '手机辅助（导出后在手机端发布）'
    default:
      return '仅导出（不自动外发）'
  }
}

/** 账号能力提示（发布页账号行 / 授权页分项能力用）。 */
export function accountCapabilityHint(account: PlatformAccountView): string {
  switch (accountDeliveryMethod(account)) {
    case 'auto':
      return '自动提交（官方接口）'
    case 'mobile':
      return '手机辅助：导出素材后在手机端发布'
    default:
      return account.platform === 'xiaohongshu'
        ? '仅导出：导出素材与文案后人工发布'
        : '仅导出：不自动外发，导出后人工上传'
  }
}
