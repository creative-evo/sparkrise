/**
 * 数字人页的纯函数（授权到期判定 / 校验 / 时区转换 / 游标）。
 *
 * 为什么到期判定要单独成函数：
 * `AS-19` 规定 `auth_expire` 必填——肖像权有时效，过期后继续用是法律风险。
 * 所以「是否过期/临期」不能只是详情里的一行小字，必须在列表上显眼。
 * 判定逻辑抽出来，列表徽标、筛选与单测用的是同一份规则。
 */

import type { AvatarCreateRequest, Page } from '@/shared/api/types'

/** 临期阈值：30 天内到期算「临期」，与页面筛选项 `within_days` 对齐。 */
export const EXPIRING_SOON_DAYS = 30

export type AuthExpiryLevel = 'expired' | 'expiring' | 'valid' | 'unknown'

export interface AuthExpiryState {
  level: AuthExpiryLevel
  label: string
  /** 距到期天数（负数表示已过期几天） */
  days: number | null
}

export function authExpiryState(
  authExpire: string | null | undefined,
  now: Date = new Date(),
): AuthExpiryState {
  if (!authExpire) {
    return { level: 'unknown', label: '未填写授权到期', days: null }
  }
  const expire = new Date(authExpire)
  if (Number.isNaN(expire.getTime())) {
    return { level: 'unknown', label: '授权到期时间无法解析', days: null }
  }
  const days = Math.ceil((expire.getTime() - now.getTime()) / 86_400_000)
  if (days <= 0) {
    return { level: 'expired', label: `授权已过期（${Math.abs(days)} 天前）`, days }
  }
  if (days <= EXPIRING_SOON_DAYS) {
    return { level: 'expiring', label: `${days} 天后到期`, days }
  }
  return { level: 'valid', label: `${days} 天后到期`, days }
}

export interface AvatarDraft {
  business_node_id: string
  avatar_name: string
  params_schema_version: string
  /** `<input type="datetime-local">` 的本地值，提交前转成带时区的 ISO */
  auth_expire_local: string
  channelsText: string
  copyright: string
  rights_status: '' | 'unknown' | 'cleared' | 'restricted' | 'expired'
  license_evidence_object_id: string
}

export type FieldErrors = Record<string, string>

export function emptyAvatarDraft(): AvatarDraft {
  return {
    business_node_id: '',
    avatar_name: '',
    params_schema_version: 'v1',
    auth_expire_local: '',
    channelsText: '',
    copyright: '',
    rights_status: '',
    license_evidence_object_id: '',
  }
}

export function isAvatarDraftDirty(draft: AvatarDraft): boolean {
  return (
    draft.business_node_id !== '' ||
    draft.avatar_name.trim() !== '' ||
    draft.auth_expire_local !== '' ||
    draft.channelsText.trim() !== '' ||
    draft.copyright.trim() !== '' ||
    draft.rights_status !== '' ||
    draft.license_evidence_object_id.trim() !== ''
  )
}

/**
 * 本地时间 → 带时区的 ISO。
 *
 * 后端仓储拒绝 naive 时间：不带偏移的「2027-01-01 00:00」在 UTC 库里
 * 会按 +8 偏移差 8 小时，肖像权到期日就错一天。`toISOString()` 输出 UTC，
 * 语义明确。
 */
export function toIsoWithTimezone(localValue: string): string | null {
  if (!localValue) {
    return null
  }
  const date = new Date(localValue)
  return Number.isNaN(date.getTime()) ? null : date.toISOString()
}

/** 带时区的 ISO（UTC）→ `<input type="datetime-local">` 需要的本地值（`toIsoWithTimezone` 的反向）。 */
export function toLocalDateTimeValue(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

export function validateAvatarDraft(draft: AvatarDraft, now: Date = new Date()): FieldErrors {
  const errors: FieldErrors = {}
  if (!draft.business_node_id.trim()) {
    errors.business_node_id = '请选择所属业务节点'
  }
  if (!draft.avatar_name.trim()) {
    errors.avatar_name = '请填写数字人名称'
  }
  if (!draft.auth_expire_local) {
    errors.auth_expire_local = '必须填写肖像授权到期时间（不允许永久授权）'
  } else {
    const iso = toIsoWithTimezone(draft.auth_expire_local)
    if (!iso) {
      errors.auth_expire_local = '授权到期时间格式不正确'
    } else if (new Date(iso).getTime() <= now.getTime()) {
      errors.auth_expire_local = '授权到期时间必须晚于当前时间'
    }
  }
  if (draft.rights_status === 'cleared' && !draft.license_evidence_object_id.trim()) {
    errors.license_evidence_object_id = '声明「有权使用」必须填写许可证据对象 ID'
  }
  return errors
}

export function toAvatarCreateRequest(draft: AvatarDraft): AvatarCreateRequest {
  const evidence = draft.license_evidence_object_id.trim()
  const copyright = draft.copyright.trim()
  return {
    business_node_id: draft.business_node_id.trim(),
    avatar_name: draft.avatar_name.trim(),
    params: {},
    auth_expire: toIsoWithTimezone(draft.auth_expire_local) ?? '',
    params_schema_version: draft.params_schema_version.trim() || 'v1',
    channels: draft.channelsText
      .split(/[,，]/)
      .map((channel) => channel.trim())
      .filter(Boolean),
    copyright: copyright === '' ? null : copyright,
    rights_status: draft.rights_status === '' ? 'unknown' : draft.rights_status,
    license_evidence_object_id: evidence === '' ? null : evidence,
  }
}

/** `next_cursor === null` 就是没有下一页。 */
export function nextPageCursor(page: Page<unknown>): string | undefined {
  return page.next_cursor ?? undefined
}
