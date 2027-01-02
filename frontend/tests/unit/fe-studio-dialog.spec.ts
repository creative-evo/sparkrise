/**
 * StudioDialog 完整流程护栏：提交字段对齐后端、needs_human 展示与 resume、下载走 getBlob。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  upload: vi.fn(),
  submitStudioJob: vi.fn(),
  getStudioJob: vi.fn(),
  resumeStudioJob: vi.fn(),
  downloadStudioKeyframes: vi.fn(),
  downloadStudioVideo: vi.fn(),
  downloadStudioSubtitles: vi.fn(),
}))

vi.mock('@/app/providers/http', () => ({
  api: {},
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))
vi.mock('@/features/upload-asset/uploader', () => ({
  createAssetUploader: () => ({ upload: mocks.upload }),
}))
vi.mock('@/features/studio/api', () => ({
  submitStudioJob: mocks.submitStudioJob,
  getStudioJob: mocks.getStudioJob,
  resumeStudioJob: mocks.resumeStudioJob,
  downloadStudioKeyframes: mocks.downloadStudioKeyframes,
  downloadStudioVideo: mocks.downloadStudioVideo,
  downloadStudioSubtitles: mocks.downloadStudioSubtitles,
}))

import StudioDialog from '@/pages/generation/StudioDialog.vue'

function pickFile(input: HTMLInputElement, files: File[]) {
  Object.defineProperty(input, 'files', { value: files, configurable: true })
}

beforeEach(() => {
  Object.values(mocks).forEach((m) => m.mockReset())
  mocks.upload.mockResolvedValue({ intent: { object_id: 'obj_1' } })
  if (!URL.createObjectURL) {
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), writable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), writable: true })
  }
})

describe('StudioDialog', () => {
  it('提交带全量参数并显示 needs_human 原因', async () => {
    mocks.submitStudioJob.mockResolvedValue({
      job_id: 'job_1',
      status: 'needs_human',
      stage: 'keyframes',
      needs_human: '门禁：关键帧待确认',
      spent_video_tokens: 1200,
      estimated_video_tokens: 220000,
      max_video_tokens: 500000,
      script_problems: ['第 2 段缺卖点'],
    })
    const wrapper = mount(StudioDialog)
    await wrapper.find('button').trigger('click')

    await wrapper.find('input[placeholder^="如 nod_xxx"]').setValue('nod_1')
    await wrapper.find('input[placeholder^="如：学生党"]').setValue('宿舍热饭')
    await wrapper.find('textarea').setValue('产品资料正文')

    const packshot = wrapper.find('input[type=file][accept="image/*"]')
    pickFile(packshot.element as HTMLInputElement, [new File(['x'], 'pack.png', { type: 'image/png' })])
    await packshot.trigger('change')

    const submitBtn = wrapper.findAll('button').find((b) => b.text().includes('生成视频'))
    expect(submitBtn).toBeTruthy()
    await submitBtn!.trigger('click')
    await flushPromises()

    expect(mocks.submitStudioJob).toHaveBeenCalledTimes(1)
    const payload = mocks.submitStudioJob.mock.calls[0][0] as Record<string, unknown>
    expect(payload.brand_id).toBe('nod_1')
    expect(payload.packshot_object_id).toBe('obj_1')
    expect(payload.resolution).toBe('720p')
    expect(payload.video_model).toBe('seedance-2.6')
    expect(payload.max_video_tokens).toBe(500000)
    expect(payload.packshot_rotate).toBe(0)
    expect(typeof payload.command_id).toBe('string')

    const text = wrapper.text()
    expect(text).toContain('需人工确认：门禁：关键帧待确认')
    expect(text).toContain('第 2 段缺卖点')
    expect(text).toContain('1200')
    // 门禁的下一步必须显眼（用户要知道先看关键帧、再点 resume 放行）
    const gate = wrapper.find('.gate')
    expect(gate.exists()).toBe(true)
    expect(gate.text()).toContain('当前阶段：keyframes')
    expect(gate.text()).toContain('查看关键帧')
    expect(gate.text()).toContain('继续生成（resume）')

    // needs_human → 出现 resume 控件，调高预算可提交
    const resumeTokens = wrapper.find('input[placeholder="可选：调高 max_video_tokens"]')
    await resumeTokens.setValue('600000')
    mocks.resumeStudioJob.mockResolvedValue({ job_id: 'job_1', status: 'running', stage: 'video' })
    const resumeBtn = wrapper.findAll('button').find((b) => b.text().includes('继续生成'))
    await resumeBtn!.trigger('click')
    await flushPromises()
    expect(mocks.resumeStudioJob).toHaveBeenCalledWith('job_1', { max_video_tokens: 600000 })
  })

  it('done 时展示下载按钮且关键帧有预览图', async () => {
    mocks.submitStudioJob.mockResolvedValue({ job_id: 'job_2', status: 'done', output: { duration_sec: 17 } })
    mocks.downloadStudioKeyframes.mockResolvedValue(new Blob(['jpg']))
    const wrapper = mount(StudioDialog)
    await wrapper.find('button').trigger('click')
    await wrapper.find('input[placeholder^="如 nod_xxx"]').setValue('nod_1')
    await wrapper.find('input[placeholder^="如：学生党"]').setValue('选题')
    await wrapper.find('textarea').setValue('产品资料')
    const packshot = wrapper.find('input[type=file][accept="image/*"]')
    pickFile(packshot.element as HTMLInputElement, [new File(['x'], 'pack.png', { type: 'image/png' })])
    await packshot.trigger('change')
    await wrapper.findAll('button').find((b) => b.text().includes('生成视频'))!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('下载成片')
    expect(wrapper.text()).toContain('下载字幕')
    const kfBtn = wrapper.findAll('button').find((b) => b.text().includes('查看关键帧'))
    await kfBtn!.trigger('click')
    await flushPromises()
    expect(mocks.downloadStudioKeyframes).toHaveBeenCalledWith('job_2')
    expect(wrapper.find('img[alt="关键帧拼图"]').exists()).toBe(true)
  })
})
