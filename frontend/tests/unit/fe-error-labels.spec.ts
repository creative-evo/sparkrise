/**
 * RO-err-01：机器错误码不上正文，可操作信息与追踪编号不丢。
 *
 * 映射只认 `shared/lib/errorLabels.ts` 这一张表（E00xx + 异常类名），
 * 页面不得再自己拼一套「错误码 → 中文」；原码与追踪编号一律不上屏（只留 data-* / console）。
 */
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { errorCodeLabel, errorCodeWithRaw } from '@/shared/lib/errorLabels'
import QuoteConfirmDialog from '@/features/submit-generation/QuoteConfirmDialog.vue'
import States from '@/shared/ui/States/States.vue'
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
  revision: '1',
} as unknown as GenerationTaskSummary

describe('错误码 → 中文（唯一映射表）', () => {
  it('E0007 / PortNotConfiguredError 给人话，未知码不编造', () => {
    expect(errorCodeLabel('E0007')).toBe('依赖的服务暂时不可用')
    expect(errorCodeLabel('PortNotConfiguredError')).toContain('不是你操作的问题')
    expect(errorCodeWithRaw('E0007')).toContain('（E0007）')
    expect(errorCodeWithRaw('E9999')).toBe('原因未知（E9999）')
  })

  it('E3002 点数不足有映射，不回显「原因未知」', () => {
    expect(errorCodeLabel('E3002')).toBe('可用点数不足，请调整任务或联系管理员')
    expect(errorCodeWithRaw('E3002')).toBe('可用点数不足，请调整任务或联系管理员（E3002）')
  })

  it('素材解析前置阻断码有中文说明（不再落「原因未知」）', () => {
    expect(errorCodeLabel('bv_license_blocked')).toContain('商业授权许可')
    expect(errorCodeLabel('bv_brand_unbound')).toContain('品牌')
    expect(errorCodeLabel('bv_no_brand_profile')).toContain('品牌档案')
    expect(errorCodeLabel('bv_object_missing')).toContain('对象清单')
  })
})

describe('页面模板不把机器码当正文', () => {
  it('ProductCard：失败卡片只显示中文原因，原码不上屏', () => {
    const wrapper = mount(ProductCard, {
      props: { task: TASK, canEdit: false, canExport: false, canManage: false },
    })

    const error = wrapper.find('.product__error')
    expect(error.text()).toContain('依赖的服务暂时不可用')
    expect(error.text()).not.toContain('错误码 E0007')
    expect(error.attributes('title') ?? '').not.toContain('E0007')
    expect(wrapper.text()).not.toContain('E0007')
    wrapper.unmount()
  })

  it('QuoteConfirmDialog：可操作 message 原样保留，traceId 与原码不上屏', () => {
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
    // 追踪编号与原码都是内部标识：不进正文，也不进 title
    expect(text).not.toContain('tr-ro-1')
    expect(wrapper.find('[title="原码 E3002"]').exists()).toBe(false)
    expect(text).not.toContain('error=E3002')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 静态守卫：内部标识不得出现在用户可见文案里（问题 9）
// ---------------------------------------------------------------------------

/** 递归收集源码文件（跳过 node_modules / dist）。 */
function walkSource(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'dist') continue
    const full = join(dir, name)
    if (statSync(full).isDirectory()) walkSource(full, out)
    else if (name.endsWith('.vue') || name.endsWith('.ts')) out.push(full)
  }
  return out
}

describe('页面不展示内部报错标识', () => {
  it('源码里不出现「追踪编号」「原码」「error=${…}」「reason=${…}」这类可见文案', () => {
    const root = join(__dirname, '..', '..', 'src')
    const patterns: [string, RegExp][] = [
      ['追踪编号', /追踪编号/],
      ['原码', /原码/],
      ['error= 代码拼接', /error=\$/],
      ['reason= 代码拼接', /reason=\$/],
      [
        '能力码括注',
        /（(?:content_edit|asset_manage|plan_manage|brand_profile|data_view_export|account_manage|conversation_use)）/,
      ],
    ]

    const offenders: string[] = []
    for (const file of walkSource(root)) {
      // 注释里写原则是允许的（也确实是给维护者看的），只看真正会渲染/拼接的代码
      const text = readFileSync(file, 'utf8')
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/\/\*[\s\S]*?\*\//g, '')
      text.split('\n').forEach((line, index) => {
        const trimmed = line.trim()
        if (trimmed.startsWith('//') || trimmed.startsWith('*')) return
        for (const [label, pattern] of patterns) {
          if (pattern.test(line)) {
            offenders.push(
              `${relative(root, file).split(sep).join('/')}:${index + 1} [${label}] ${trimmed.slice(0, 80)}`,
            )
          }
        }
      })
    }

    expect(
      offenders,
      offenders.length ? `以下位置仍把内部标识渲染给用户：\n  ${offenders.join('\n  ')}` : '',
    ).toEqual([])
  })
})

describe('六态占位不渲染追踪编号', () => {
  it('traceId 只进 data-trace-id，正文看不到', () => {
    const wrapper = mount(States, {
      props: { kind: 'error', title: '没读到数据', description: '请稍后重试', traceId: 'trace-abc' },
    })

    expect(wrapper.text()).not.toContain('trace-abc')
    expect(wrapper.text()).not.toContain('追踪编号')
    expect(wrapper.attributes('data-trace-id')).toBe('trace-abc')
    wrapper.unmount()
  })
})
