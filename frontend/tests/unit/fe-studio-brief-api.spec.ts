/**
 * B-studio / B-briefs / 镜头卡前端 API 封装护栏。
 *
 * 钉住：
 * - 路径与 HTTP 方法对齐 SR 后端路由（studio-jobs / brief-plans / shotcards）
 * - resume / 下载走对方法（下载用 getBlob，不再把二进制当 JSON 解析）
 * - BV 素材 UID 由 sha256 推导（`ast_<sha256[:32]>`，与后端 asset_uid_for 一致）
 * - sendBlob 成功回 Blob，失败仍按 JSON 错误信封抛 ApiError
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Mock } from 'vitest'

vi.mock('@/app/providers/http', () => ({
  api: {
    get: vi.fn(),
    getBlob: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    request: vi.fn(),
    delete: vi.fn(),
  },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import {
  downloadStudioKeyframes,
  downloadStudioSubtitles,
  downloadStudioVideo,
  getStudioJob,
  resumeStudioJob,
  submitStudioJob,
} from '@/features/studio/api'
import { getBriefPlan, submitBriefPlan } from '@/features/brief-plan/api'
import { bvAssetUidOf, getAssetShotcards } from '@/features/shotcard/api'
import { sendBlob } from '@/shared/api/transport'

const getMock = api.get as unknown as Mock
const getBlobMock = api.getBlob as unknown as Mock
const postMock = api.post as unknown as Mock

beforeEach(() => {
  getMock.mockReset()
  getBlobMock.mockReset()
  postMock.mockReset()
  getMock.mockResolvedValue({})
  getBlobMock.mockResolvedValue(new Blob(['x']))
  postMock.mockResolvedValue({})
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('studio API 路径与方法', () => {
  it('提交 202 走 POST /api/v1/production/studio-jobs，payload 原样送', async () => {
    await submitStudioJob({
      brand_id: 'nod_1',
      topic: '选题',
      product_doc_text: '资料',
      packshot_object_id: 'obj_1',
      duration_sec: 30,
      stop_after: 'keyframes',
    })
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/production/studio-jobs')
    expect(body.stop_after).toBe('keyframes')
  })

  it('轮询 GET 带 job_id 且编码', async () => {
    await getStudioJob('job/1')
    expect(getMock.mock.calls[0][0]).toBe('/api/v1/production/studio-jobs/job%2F1')
  })

  it('resume 走 POST .../resume，空 body 也发 {}', async () => {
    await resumeStudioJob('job_1')
    expect(postMock.mock.calls[0]).toEqual(['/api/v1/production/studio-jobs/job_1/resume', {}])
    postMock.mockClear()
    await resumeStudioJob('job_1', { stop_after: 'keyframes', max_video_tokens: 400000 })
    expect(postMock.mock.calls[0][1]).toEqual({ stop_after: 'keyframes', max_video_tokens: 400000 })
  })

  it('三个下载都走 getBlob（不是 get，避免二进制被当 JSON 解析）', async () => {
    await downloadStudioVideo('job_1')
    await downloadStudioKeyframes('job_1')
    await downloadStudioSubtitles('job_1')
    expect(getBlobMock.mock.calls.map((call) => call[0])).toEqual([
      '/api/v1/production/studio-jobs/job_1/video',
      '/api/v1/production/studio-jobs/job_1/keyframes',
      '/api/v1/production/studio-jobs/job_1/subtitles',
    ])
    expect(getMock).not.toHaveBeenCalled()
  })
})

describe('briefs/plan API 路径', () => {
  it('提交 POST /api/v1/production/brief-plans，轮询 GET 同前缀', async () => {
    await submitBriefPlan({ brand_id: 'nod_1', brief: '一句话', n: 3 })
    expect(postMock.mock.calls[0][0]).toBe('/api/v1/production/brief-plans')
    await getBriefPlan('plan_1')
    expect(getMock.mock.calls[0][0]).toBe('/api/v1/production/brief-plans/plan_1')
  })
})

describe('镜头卡 API', () => {
  it('bvAssetUidOf 按 BV 内容寻址契约取 sha256 前 32 位', () => {
    const hex = 'ab'.repeat(32)
    expect(bvAssetUidOf(hex)).toBe('ast_' + 'ab'.repeat(16))
    expect(bvAssetUidOf(hex.toUpperCase())).toBe('ast_' + 'ab'.repeat(16))
    expect(bvAssetUidOf('short')).toBeNull()
    expect(bvAssetUidOf(null)).toBeNull()
  })

  it('取镜头卡 GET /api/v1/ai/assets/{uid}/shotcards', async () => {
    await getAssetShotcards('ast_abc')
    expect(getMock.mock.calls[0][0]).toBe('/api/v1/ai/assets/ast_abc/shotcards')
  })
})

describe('sendBlob 传输', () => {
  const originalFetch = globalThis.fetch
  afterEach(() => {
    globalThis.fetch = originalFetch
  })

  it('成功返回 Blob', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(new Blob(['mp4']), { status: 200, headers: { 'content-type': 'video/mp4' } }),
    ) as unknown as typeof fetch
    const result = await sendBlob({ method: 'GET', path: '/api/v1/production/studio-jobs/j/video' })
    expect(await result.data.text()).toBe('mp4')
    const init = (globalThis.fetch as unknown as Mock).mock.calls[0][1] as RequestInit
    expect(init.credentials).toBe('include')
  })

  it('非 2xx JSON 信封抛 ApiError（保留后端 code/message）', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ code: 'E0004', message: '该短片没有字幕', trace_id: 't-1' }), {
        status: 404,
        headers: { 'content-type': 'application/json' },
      }),
    ) as unknown as typeof fetch
    await expect(
      sendBlob({ method: 'GET', path: '/api/v1/production/studio-jobs/j/subtitles' }),
    ).rejects.toMatchObject({ kind: 'http', httpStatus: 404, code: 'E0004', traceId: 't-1' })
  })
})
