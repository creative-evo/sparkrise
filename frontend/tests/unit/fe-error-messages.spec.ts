/**
 * 错误文案层：**内部校验原文不上屏**，但追踪编号照常给。
 *
 * 触发这次修复的真实现象：`GET /account/points-accounts` 恒 400，界面把
 * `scope_kind=workspace 时 workspace_id 必填` 原样摊给用户——用户既看不懂，
 * 页面还把内部列名暴露了（而且那句话本身是后端 bug 的产物）。
 *
 * 两条方向都要守：
 * - 技术腔的 message **必须**被换成人话，`trace_id` 必须保留；
 * - 后端写的正常人话（如「可用点数不足」「库内已有同名素材」）**不能**被洗掉，
 *   否则用户会失去唯一可执行的线索。
 */

import { describe, expect, it } from 'vitest'

import {
  ApiError,
  UNKNOWN_ERROR_MESSAGE,
  fromErrorEnvelope,
  looksTechnicalMessage,
} from '@/shared/api/errors'

describe('技术文案识别', () => {
  it('识别 key=value 与 snake_case 字段名', () => {
    expect(looksTechnicalMessage('scope_kind=workspace 时 workspace_id 必填')).toBe(true)
    expect(looksTechnicalMessage('非法 scope_kind [\'tenant\']')).toBe(true)
    expect(looksTechnicalMessage('initial_points 不能为负')).toBe(true)
    expect(looksTechnicalMessage('NoneType object is not subscriptable')).toBe(true)
  })

  it('不把正常人话当技术文案', () => {
    expect(looksTechnicalMessage('可用点数不足')).toBe(false)
    expect(looksTechnicalMessage('库内已有同名素材')).toBe(false)
    expect(looksTechnicalMessage('')).toBe(false)
  })
})

describe('错误信封 → 用户文案', () => {
  it('points-accounts 的内部校验原文被换成人话，trace_id 保留', () => {
    const error = fromErrorEnvelope(
      {
        code: 'E0001',
        message: 'scope_kind=workspace 时 workspace_id 必填',
        trace_id: 'trace-9f2a',
        data: { reason: 'VALIDATION_FAILED' },
      },
      400,
    )
    expect(error.message).not.toContain('scope_kind')
    expect(error.message).not.toContain('workspace_id')
    expect(error.message).toContain('字段')
    // 排查线索不能丢
    expect(error.traceId).toBe('trace-9f2a')
    expect(error.developerMessage).toBe('scope_kind=workspace 时 workspace_id 必填')
  })

  it('后端写的正常提示原样展示（不过度替换）', () => {
    const error = fromErrorEnvelope(
      { code: 'E3002', message: '可用点数不足', trace_id: 't-1', data: {} },
      409,
    )
    expect(error.message).toBe('可用点数不足')
  })

  it('5xx 一律兜底，不把服务端细节给用户', () => {
    const error = fromErrorEnvelope(
      { code: 'E0006', message: 'IntegrityError: duplicate entry', trace_id: 't-2', data: {} },
      500,
    )
    expect(error.message).toBe(UNKNOWN_ERROR_MESSAGE)
    expect(error.traceId).toBe('t-2')
  })

  it('直接构造 ApiError 也走同一层文案', () => {
    const error = new ApiError({
      kind: 'http',
      httpStatus: 400,
      code: 'E0001',
      message: 'library_id 必填',
    })
    expect(error.message).not.toContain('library_id')
  })
})
