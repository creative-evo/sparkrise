/**
 * RO-err-01：机器错误码不上正文，可操作信息与追踪编号不丢。
 *
 * 映射只认 `shared/lib/errorLabels.ts` 这一张表（E00xx + 异常类名），
 * 页面不得再自己拼一套「错误码 → 中文」。原码允许留在 title / 括注里供排查。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { errorCodeLabel, errorCodeWithRaw } from '@/shared/lib/errorLabels'
import QuoteConfirmDialog from '@/features/submit-generation/QuoteConfirmDialog.vue'
import ProductCard from '@/pages/products/ProductCard.vue'
import type { GenerationTaskSummary, PointsQuoteView } from '@/shared/api/types'

const QUOTE: PointsQuoteView = {
  quote_id: 'q-1',
  action: 'generation.create',
  cost_points: 1,
  pricing_policy_id: 'policy-1',
  input_hash: 'hash-1',
  model_version_id: null,
  expires_at: '2026-12-13T00:00:00Z',
  signature: 'sig-1',
}

const TASK = {
  task_id: 'gt_0000000001',
  content_id: 'ct_0000000001',
  mode: 'video',
  ratio: '9:16',
  status: 'failed',
  progress: 0,
  cost_points: 1,
  artifact_id: null,
  has_output: false,
  error_code: 'E0007',
  created_at: '2026-12-13T00:00:00Z',
  finished_at: '2026-12-13T00:10:00Z',
  revision: 1,
} as unknown as GenerationTaskSummary

describe('错误码 → 中文（唯一映射表）', () => {
  it('E0007 / PortNotConfiguredError 给人话，未知码不编造', () => {
    expect(errorCodeLabel('E0007')).toBe('依赖的服务暂时不可用')
    expect(errorCodeLabel('PortNotConfiguredError')).toContain('不是你操作的问题')
    expect(errorCodeWithRaw('E0007')).toContain('（E0007）')
    expect(errorCodeWithRaw('E9999')).toBe('原因未知（E9999）')
  })
})

describe('页面模板不把机器码当正文', () => {
  it('ProductCard：失败卡片显示中文原因，原码只在 title', () => {
    const wrapper = mount(ProductCard, {
      props: { task: TASK, canEdit: false, canExport: false, canManage: false },
    })

    const error = wrapper.find('.product__error')
    expect(error.text()).toContain('依赖的服务暂时不可用')
    expect(error.text()).not.toContain('错误码 E0007')
    expect(error.attributes('title')).toContain('E0007')
    wrapper.unmount()
  })

  it('QuoteConfirmDialog：可操作 message 与 traceId 原样保留，原码只在 title', () => {
    const wrapper = mount(QuoteConfirmDialog, {
      props: {
        open: true,
        quote: QUOTE,
        phase: 'failed',
        failure: 'other',
        errorMessage: '可用点数不足，请充值或调额后重试',
        errorCode: 'E3002',
        traceId: 'tr-ro-1',
        reconciledTask: null,
        canRetry: false,
        canClose: true,
        summary: [],
      },
      global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    })

    const text = wrapper.text()
    expect(text).toContain('可用点数不足，请充值或调额后重试')
    expect(text).toContain('tr-ro-1')
    expect(wrapper.find('[title="原码 E3002"]').exists()).toBe(true)
    expect(text).not.toContain('error=E3002')
    wrapper.unmount()
  })
})
