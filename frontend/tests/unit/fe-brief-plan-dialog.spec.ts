/**
 * BriefPlanDialog 护栏：提交字段对齐 SR `brief-plans` 请求、渲染审批卡与候选。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  submitBriefPlan: vi.fn(),
  getBriefPlan: vi.fn(),
}))

vi.mock('@/app/providers/http', () => ({
  api: {},
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))
vi.mock('@/features/brief-plan/api', () => ({
  submitBriefPlan: mocks.submitBriefPlan,
  getBriefPlan: mocks.getBriefPlan,
}))

import BriefPlanDialog from '@/pages/generation/BriefPlanDialog.vue'

beforeEach(() => {
  mocks.submitBriefPlan.mockReset()
  mocks.getBriefPlan.mockReset()
})

describe('BriefPlanDialog', () => {
  it('提交 brief 并展示审批卡与候选脚本', async () => {
    mocks.submitBriefPlan.mockResolvedValue({
      plan_id: 'plan_1',
      status: 'done',
      card: { recommended: 'c1', guardrails: ['禁用词：最'] },
      candidates: [
        { id: 'c1', title: '晚自习后的热饭', angle: '场景痛点', verdict: 'pass', score: 8.5, text: '正文脚本' },
      ],
    })
    const wrapper = mount(BriefPlanDialog)
    await wrapper.find('button').trigger('click')

    await wrapper.find('input[placeholder="如 nod_xxx"]').setValue('nod_1')
    await wrapper.find('textarea').setValue('晚自习后 10 分钟吃上热饭')
    await wrapper.find('input[placeholder="如 douyin / xiaohongshu"]').setValue('douyin')
    await wrapper.find('input[placeholder="如 15 / 30"]').setValue('30')
    await wrapper.find('input[placeholder="ast_xxx, ast_yyy"]').setValue('ast_a, ast_b')

    await wrapper.findAll('button').find((b) => b.text().includes('生成脚本候选'))!.trigger('click')
    await flushPromises()

    expect(mocks.submitBriefPlan).toHaveBeenCalledTimes(1)
    const payload = mocks.submitBriefPlan.mock.calls[0][0] as Record<string, unknown>
    expect(payload).toMatchObject({
      brand_id: 'nod_1',
      brief: '晚自习后 10 分钟吃上热饭',
      n: 3,
      platform: 'douyin',
      duration_sec: 30,
      asset_uids: ['ast_a', 'ast_b'],
    })
    expect(typeof payload.command_id).toBe('string')

    const text = wrapper.text()
    expect(text).toContain('审批卡（card）')
    expect(text).toContain('晚自习后的热饭')
    expect(text).toContain('场景痛点')
    expect(text).toContain('8.5')
    expect(text).toContain('正文脚本')
  })

  it('缺 brand_id 时不发请求并提示', async () => {
    const wrapper = mount(BriefPlanDialog)
    await wrapper.find('button').trigger('click')
    await wrapper.find('textarea').setValue('只有 brief')
    await wrapper.findAll('button').find((b) => b.text().includes('生成脚本候选'))!.trigger('click')
    await flushPromises()
    expect(mocks.submitBriefPlan).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('请填写 brand_id 与 brief')
  })
})
