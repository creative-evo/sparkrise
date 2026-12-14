/**
 * 错误提示映射：同一个 403/409 有五种来源，提示对象必须不同。
 *
 * 这是 `admin_deps.py` 顶部表格的前端一半：搞错会让人去求错人
 * （让审批人重验 vs 让自己重验），或以为系统坏了（参数变了 vs 权限没了）。
 */
import { describe, expect, it } from 'vitest'

import { ApiError, describeAdminError } from '@/shared/api/errors'

function err(code: string, reason?: string): ApiError {
  return new ApiError({
    kind: 'http',
    httpStatus: 403,
    code,
    message: '后端受审文案',
    data: reason ? { reason } : {},
  })
}

describe('describeAdminError', () => {
  it('客户会话被拒：提示「这是管理端」，不是「请重新登录」', () => {
    const message = describeAdminError(err('E0002', 'AUTH_REALM_MISMATCH'))
    expect(message).toContain('管理端')
    expect(message).toContain('客户会话')
  })

  it('审批人 MFA 超窗：明确让审批人重验', () => {
    const message = describeAdminError(err('E0003', 'APPROVER_REAUTH_REQUIRED'))
    expect(message).toContain('审批人')
  })

  it('申请人/执行人 MFA 超窗：让「你」重验，不是审批人', () => {
    const message = describeAdminError(err('E0003', 'AUTH_MFA_REQUIRED'))
    expect(message).toContain('你')
    expect(message).not.toContain('审批人')
  })

  it('自批被拒：说明需要另一位人员', () => {
    expect(describeAdminError(err('E0005', 'AUTH_SELF_APPROVAL_DENIED'))).toContain('另一位')
  })

  it('参数被改：提示重新查看，而不是「权限不足」', () => {
    const message = describeAdminError(err('E0005', 'OPERATION_CHANGED'))
    expect(message).toContain('参数已变化')
  })

  it('未接线：说明是后端明确拒绝且无副作用', () => {
    const message = describeAdminError(err('E0007', 'NOT_IMPLEMENTED'))
    expect(message).toContain('尚未接线')
    expect(message).toContain('副作用')
  })

  it('未知 reason 回落到后端受审 message（不展示 provider 原文）', () => {
    expect(describeAdminError(err('E0006'))).toBe('后端受审文案')
  })

  it('ApiError 的判定 getter 与 reason 对齐', () => {
    expect(err('E0002', 'AUTH_REALM_MISMATCH').isRealmMismatch).toBe(true)
    expect(err('E0002', 'AUTH_SESSION_EXPIRED').isSessionExpired).toBe(true)
    expect(err('E0003', 'AUTH_CSRF_INVALID').isCsrfInvalid).toBe(true)
    expect(err('E0007', 'NOT_IMPLEMENTED').isNotImplemented).toBe(true)
  })
})
