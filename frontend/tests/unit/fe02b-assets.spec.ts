/**
 * FE-02B 的契约级单测：只测「错一次后果重」的五处。
 *
 * 1. 上传三步顺序：intent → PUT（对象存储）→ completion，且 completion
 *    用的是**服务端返回的 intent id**（不是自己拼的）
 * 2. 签名过期（403 / 已过期的时间戳）→ **重新申请 intent**，不复用旧 URL
 * 3. MIME / 大小超限在客户端就被拒，**一个请求都不发**
 * 4. `next_cursor === null` 时页面不出现「加载更多」
 * 5. 上传完成显示「等待解析」，不出现「已完成」
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { UploadPanel } from '@/features/upload-asset'
import type { UploadRow } from '@/features/upload-asset'
import {
  ObjectPutError,
  createAssetUploader,
  type PutObjectFn,
  type UploaderDeps,
} from '@/features/upload-asset/uploader'
import { MAX_OBJECT_BYTES, validateUploadFile } from '@/features/upload-asset/validate'
import type { AssetView, Page, UploadIntentView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

// ---------------------------------------------------------------------------
// 上传编排
// ---------------------------------------------------------------------------

const SHA = 'a'.repeat(64)

function makeFile(name = 'cover.png', type = 'image/png', size = 8): File {
  return new File([new Uint8Array(size)], name, { type })
}

interface Harness {
  calls: string[]
  uploader: ReturnType<typeof createAssetUploader>
  post: Mock
  put: Mock
}

function buildHarness(options: { put?: PutObjectFn; expiredIntents?: number[] } = {}): Harness {
  const calls: string[] = []
  let seq = 0

  const post = vi.fn(async (path: string) => {
    if (path.endsWith('/completion')) {
      const intentId = decodeURIComponent(path.split('/upload-intents/')[1]?.split('/')[0] ?? '')
      calls.push(`completion:${intentId}`)
      return {
        upload_intent_id: intentId,
        object_id: intentId,
        status: 'ready',
        verified_source: 'head',
      }
    }
    if (path === '/api/v1/asset/upload-intents') {
      seq += 1
      calls.push(`intent:${seq}`)
      const expired = options.expiredIntents?.includes(seq) ?? false
      return {
        upload_intent_id: `intent-${seq}`,
        object_id: `intent-${seq}`,
        object_key: `object-${seq}.png`,
        upload_url: `https://storage.example/${seq}`,
        expires_at: expired
          ? new Date(Date.now() - 60_000).toISOString()
          : new Date(Date.now() + 600_000).toISOString(),
        content_type: 'image/png',
        max_bytes: 1024,
      } satisfies UploadIntentView
    }
    throw new Error(`unexpected path ${path}`)
  })

  const put = vi.fn(async (request: { url: string }) => {
    calls.push(`put:${request.url}`)
    return { etag: 'etag-1', objectVersion: 'version-1' }
  })

  const deps: UploaderDeps = {
    api: { post } as unknown as UploaderDeps['api'],
    putObject: (options.put ?? (put as unknown as PutObjectFn)) as PutObjectFn,
    digest: async () => SHA,
  }

  return { calls, uploader: createAssetUploader(deps), post, put }
}

describe('私有直传：三步顺序', () => {
  it('intent → PUT 到存储 → completion，completion 用服务端 intent id', async () => {
    const harness = buildHarness()
    const result = await harness.uploader.upload(makeFile())

    expect(harness.calls).toEqual([
      'intent:1',
      'put:https://storage.example/1',
      'completion:intent-1',
    ])

    // 第二步是直传：PUT 的目标地址是 intent 给的签名 URL，不是后端 API
    expect(harness.put).toHaveBeenCalledTimes(1)
    const putRequest = harness.put.mock.calls[0]?.[0] as { url: string; contentType: string }
    expect(putRequest.url).toBe('https://storage.example/1')
    expect(putRequest.contentType).toBe('image/png')

    // 完成上报带的是本地算好的指纹与真实字节数
    const completionCall = harness.post.mock.calls.find((call) =>
      String(call[0]).endsWith('/completion'),
    )
    const completionBody = completionCall?.[1] as Record<string, unknown>
    expect(completionBody).toEqual({
      object_version: 'version-1',
      object_etag: 'etag-1',
    })
    // 202 受理 ≠ 已解析：结果里保留服务端的校验依据
    expect(result.verifiedSource).toBe('head')
    expect(result.completion.status).toBe('ready')
  })

  it('申请 intent 时带 mime 与 sha256（不是 content_type / declared_bytes）', async () => {
    const harness = buildHarness()
    await harness.uploader.upload(makeFile())

    const intentBody = harness.post.mock.calls[0]?.[1] as Record<string, unknown>
    expect(intentBody).toEqual({
      purpose: 'asset',
      mime: 'image/png',
      size_bytes: 8,
      sha256: SHA,
    })
  })
})

describe('签名过期：重新申请而不是复用', () => {
  it('PUT 返回 403 → 换新 intent 并整段重传', async () => {
    let attempts = 0
    const putMock = vi.fn(async (_request: { url: string }) => {
      attempts += 1
      if (attempts === 1) {
        throw new ObjectPutError(403, '直传失败（HTTP 403）')
      }
      return { etag: 'etag-2', objectVersion: 'version-2' }
    })

    const harness = buildHarness({ put: putMock as unknown as PutObjectFn })

    const notes: string[] = []
    const result = await harness.uploader.upload(makeFile(), {
      onProgress: (detail) => {
        if (detail.note) {
          notes.push(detail.note)
        }
      },
    })

    // 两次 intent：第二次是**新申请**，不是复用旧 URL
    const intentCalls = harness.calls.filter((call) => call.startsWith('intent:'))
    expect(intentCalls).toEqual(['intent:1', 'intent:2'])

    const putUrls = putMock.mock.calls.map((call) => (call[0] as { url: string }).url)
    expect(putUrls).toEqual(['https://storage.example/1', 'https://storage.example/2'])

    // completion 只能落在**新** intent 上（旧 intent 的清单没被完成过）
    const completionCalls = harness.calls.filter((call) => call.startsWith('completion:'))
    expect(completionCalls).toEqual(['completion:intent-2'])
    expect(result.intent.upload_intent_id).toBe('intent-2')

    // 用户要能看见「正在重新获取上传链接」，而不是进度条无声归零
    expect(notes.some((note) => note.includes('上传链接已过期'))).toBe(true)
  })

  it('intent 的 expires_at 已过期 → 直接换新 intent，不浪费一次注定 403 的 PUT', async () => {
    const harness = buildHarness({ expiredIntents: [1] })
    const result = await harness.uploader.upload(makeFile())

    const puts = harness.calls.filter((call) => call.startsWith('put:'))
    expect(puts).toEqual(['put:https://storage.example/2'])
    expect(result.intent.upload_intent_id).toBe('intent-2')
  })

  it('连续过期不会无限重试（最多重申请一次）', async () => {
    const put = vi.fn(async () => {
      throw new ObjectPutError(403, '直传失败（HTTP 403）')
    })
    const harness = buildHarness({ put: put as unknown as PutObjectFn })

    await expect(harness.uploader.upload(makeFile())).rejects.toBeInstanceOf(ObjectPutError)
    expect(harness.calls.filter((call) => call.startsWith('intent:'))).toHaveLength(2)
    expect(put).toHaveBeenCalledTimes(2)
    // 失败时不能发 completion：没传完就上报等于让服务端核对一个不存在的对象
    expect(harness.calls.some((call) => call.startsWith('completion:'))).toBe(false)
  })
})

describe('本地预校验：不发请求就拒', () => {
  it('MIME 不在白名单 → 拒，且 uploader 一个请求都不发', async () => {
    const harness = buildHarness()
    await expect(harness.uploader.upload(makeFile('notes.txt', 'text/plain'))).rejects.toThrow()
    expect(harness.calls).toEqual([])
  })

  it('超过 512 MiB → 拒（用 size 字段判定，不真分配内存）', () => {
    const file = { name: 'huge.mp4', type: 'video/mp4', size: MAX_OBJECT_BYTES + 1 }
    const result = validateUploadFile(file)
    expect(result.ok).toBe(false)
    expect(result.reason).toBe('size')
    expect(result.message).toContain('上限')
  })

  it('空 MIME 按扩展名兜底；未知扩展名判为不支持', () => {
    expect(validateUploadFile({ name: 'data.csv', type: '', size: 10 }).mime).toBe('text/csv')
    expect(validateUploadFile({ name: 'weird.bin', type: '', size: 10 }).ok).toBe(false)
    expect(validateUploadFile({ name: 'x.png', type: 'image/png', size: 0 }).reason).toBe('empty')
  })
})

// ---------------------------------------------------------------------------
// 页面：游标分页与解析状态
// ---------------------------------------------------------------------------

function makeAsset(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'asset-1',
    library_id: 'lib-1',
    business_node_id: 'node-1',
    category_id: null,
    asset_type: 'image',
    file_key: 'asset/t/x.png',
    sha256_hex: SHA,
    size_bytes: 2048,
    duration_sec: 0,
    status: 'ready',
    version: 1,
    uploader: 'acc-1',
    rights_status: 'cleared',
    tags: [],
    ai_tags: [],
    license: null,
    auth_expire: null,
    channels: [],
    commercial: false,
    angles_3d: [],
    project_tags: [],
    degraded: false,
    error_code: null,
    current_version_id: null,
    revision: '3',
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

const getMock = api.get as unknown as Mock

function primePage(page: Page<AssetView>): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/assets') {
      return page
    }
    if (path === '/api/v1/asset/categories') {
      return []
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return page.items[0] ?? makeAsset()
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountAssetsPage() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['asset_manage']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div />' } }],
  })
  await router.push('/')

  const wrapper = mount(AssetsPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('素材网格：next_cursor 是唯一的分页真值', () => {
  it('next_cursor 有值 → 出现「加载更多」', async () => {
    primePage({ items: [makeAsset()], next_cursor: 'cursor-2' })
    const wrapper = await mountAssetsPage()
    expect(wrapper.text()).toContain('加载更多')
    wrapper.unmount()
  })

  it('next_cursor 为 null → 不出现「加载更多」，并说明已到末尾', async () => {
    primePage({ items: [makeAsset()], next_cursor: null })
    const wrapper = await mountAssetsPage()
    expect(wrapper.text()).not.toContain('加载更多')
    expect(wrapper.text()).toContain('已到本列表末尾')
    wrapper.unmount()
  })

  it('空库 → 三层空态里的 empty，并给「上传第一个素材」动作', async () => {
    primePage({ items: [], next_cursor: null })
    const wrapper = await mountAssetsPage()
    expect(wrapper.text()).toContain('还没有素材')
    expect(wrapper.text()).toContain('上传第一个素材')
    wrapper.unmount()
  })
})

describe('上传面板：传完 ≠ 已解析', () => {
  it('awaiting-parse 显示「准备提交解析」，绝不出现「已完成」', () => {
    const rows: UploadRow[] = [
      {
        id: 'row-1',
        name: 'cover.png',
        sizeBytes: 1024,
        phase: 'awaiting-parse',
        loadedBytes: 1024,
        attempt: 1,
        verifiedSource: 'head',
      },
    ]
    const wrapper = mount(UploadPanel, { props: { rows, canManage: true } })
    expect(wrapper.text()).toContain('准备提交 AI 解析')
    expect(wrapper.text()).toContain('head')
    expect(wrapper.text()).not.toContain('已完成')
    wrapper.unmount()
  })

  it('parsing 显示真实进度，parsed 才显示解析完成', () => {
    const rows: UploadRow[] = [
      {
        id: 'row-3',
        name: 'clip.mp4',
        sizeBytes: 2048,
        phase: 'parsing',
        loadedBytes: 2048,
        attempt: 1,
        parseProgress: 40,
        parseStage: 'probe',
      },
    ]
    const wrapper = mount(UploadPanel, { props: { rows, canManage: true } })
    expect(wrapper.text()).toContain('AI 解析中')
    expect(wrapper.text()).toContain('probe')
    expect(wrapper.text()).toContain('40%')
    wrapper.unmount()

    const doneWrapper = mount(UploadPanel, {
      props: {
        rows: [{ ...rows[0]!, phase: 'parsed', parseProgress: 100, parseStage: 'done' }],
        canManage: true,
      },
    })
    expect(doneWrapper.text()).toContain('AI 解析完成')
    doneWrapper.unmount()
  })

  it('parse-failed 显示失败原因并给「重试解析」按钮', () => {
    const rows: UploadRow[] = [
      {
        id: 'row-4',
        name: 'clip.mp4',
        sizeBytes: 2048,
        phase: 'parse-failed',
        loadedBytes: 2048,
        attempt: 1,
        errorMessage: 'AI 解析失败（transcript_empty）',
      },
    ]
    const wrapper = mount(UploadPanel, { props: { rows, canManage: true } })
    expect(wrapper.text()).toContain('transcript_empty')
    expect(wrapper.text()).toContain('重试解析')
    wrapper.unmount()
  })

  it('上传中只展示已传字节（不冒充处理进度）', () => {
    const rows: UploadRow[] = [
      {
        id: 'row-2',
        name: 'clip.mp4',
        sizeBytes: 2048,
        phase: 'uploading',
        loadedBytes: 512,
        attempt: 1,
      },
    ]
    const wrapper = mount(UploadPanel, { props: { rows, canManage: true } })
    expect(wrapper.text()).toContain('已传')
    expect(wrapper.text()).toContain('512 B')
    expect(wrapper.text()).not.toContain('已完成')
    wrapper.unmount()
  })
})
