/**
 * `AS-40` 第 4 步的契约级单测：上传完必须登记素材主档。
 *
 * 之前只做到 completion（202 受理），`asset_asset` 表没有行，素材库列表
 * 永远为空。这里钉住四件事：
 *
 * 1. 给了挂载节点 → 顺序是 intent → PUT → completion → **POST /asset/assets**；
 * 2. 请求体只发后端白名单字段（`extra="forbid"`），文件事实不由客户端报；
 * 3. 没给挂载节点（如指标导入）→ **不发** `AS-40`，避免凭空多素材；
 * 4. `AS-40` 失败要能与「上传失败」区分（登记失败 / 内容重复）。
 */

import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/shared/api/errors'
import { UPLOAD_ENDPOINTS } from '@/features/upload-asset/uploader'
import {
  AssetRegistrationError,
  DuplicateAssetError,
  createAssetUploader,
  describeUploadError,
} from '@/features/upload-asset/uploader'
import type { PutObjectFn, UploaderDeps } from '@/features/upload-asset/uploader'
import type { AssetView, UploadIntentView } from '@/shared/api/types'

const SHA = 'b'.repeat(64)
const ROOT_NODE = 'nod_test_root'

function makeFile(name = 'cover.png', type = 'image/png', size = 8): File {
  return new File([new Uint8Array(size)], name, { type })
}

function assetView(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'ast_new',
    library_id: 'lib-1',
    business_node_id: ROOT_NODE,
    category_id: null,
    asset_type: 'image',
    file_key: 'assets/x/cover.png',
    sha256_hex: SHA,
    size_bytes: 8,
    duration_sec: 0,
    status: 'pending',
    version: 1,
    uploader: 'acc-1',
    rights_status: 'unknown',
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
    revision: '1',
    created_at: '2026-12-12T00:00:00Z',
    updated_at: '2026-12-12T00:00:00Z',
    ...overrides,
  }
}

interface Harness {
  calls: string[]
  uploader: ReturnType<typeof createAssetUploader>
  createAsset: ReturnType<typeof vi.fn>
}

function buildHarness(createAssetImpl?: (body: Record<string, unknown>) => Promise<AssetView>): Harness {
  const calls: string[] = []

  let declaredMime = 'image/png'
  const post = vi.fn(async (path: string, body?: unknown) => {
    if (path.endsWith('/completion')) {
      const intentId = decodeURIComponent(path.split('/upload-intents/')[1]?.split('/')[0] ?? '')
      calls.push('completion')
      return {
        upload_intent_id: intentId,
        object_id: intentId,
        status: 'ready',
        verified_source: 'head',
      }
    }
    if (path === UPLOAD_ENDPOINTS.intents) {
      calls.push('intent')
      declaredMime = String((body as { mime?: string } | undefined)?.mime ?? declaredMime)
      return {
        upload_intent_id: 'obj_1',
        object_id: 'obj_1',
        object_key: 'object-1.png',
        upload_url: 'https://storage.example/1',
        expires_at: new Date(Date.now() + 600_000).toISOString(),
        content_type: declaredMime,
        max_bytes: 1024,
      } satisfies UploadIntentView
    }
    throw new Error(`unexpected path ${path}`)
  })

  const put = vi.fn(async () => {
    calls.push('put')
    return { etag: 'etag-1', objectVersion: 'version-1' }
  })

  const createAsset = vi.fn(async (body: Record<string, unknown>) => {
    calls.push('create-asset')
    return createAssetImpl ? createAssetImpl(body) : assetView()
  })

  const deps: UploaderDeps = {
    api: { post } as unknown as UploaderDeps['api'],
    putObject: put as unknown as PutObjectFn,
    digest: async () => SHA,
    createAsset: createAsset as unknown as UploaderDeps['createAsset'],
  }

  return { calls, uploader: createAssetUploader(deps), createAsset }
}

describe('AS-40：上传之后登记素材主档', () => {
  it('给了挂载节点 → 第 4 步发 POST /asset/assets，且只发白名单字段', async () => {
    const harness = buildHarness()
    const result = await harness.uploader.upload(makeFile(), { businessNodeId: ROOT_NODE })

    expect(harness.calls).toEqual(['intent', 'put', 'completion', 'create-asset'])

    const body = harness.createAsset.mock.calls[0]?.[0] as Record<string, unknown>
    // 文件事实（file_key / sha256 / size_bytes）**不进**请求体：服务端从清单取
    expect(Object.keys(body).sort()).toEqual(
      ['asset_type', 'business_node_id', 'command_id', 'upload_intent_id'].sort(),
    )
    expect(body).toMatchObject({
      upload_intent_id: 'obj_1',
      business_node_id: ROOT_NODE,
      // 由 MIME 推导，不是硬编码
      asset_type: 'image',
    })
    expect(typeof body.command_id).toBe('string')

    // 结果里带 AS-40 返回的素材，列表据此刷新
    expect(result.asset?.asset_id).toBe('ast_new')
    expect(result.asset?.business_node_id).toBe(ROOT_NODE)
  })

  it('asset_type 由 MIME 推导：video/mp4 → video，PDF → document', async () => {
    const video = buildHarness()
    await video.uploader.upload(makeFile('clip.mp4', 'video/mp4'), { businessNodeId: ROOT_NODE })
    expect((video.createAsset.mock.calls[0]?.[0] as Record<string, unknown>).asset_type).toBe('video')

    const pdf = buildHarness()
    await pdf.uploader.upload(makeFile('doc.pdf', 'application/pdf'), { businessNodeId: ROOT_NODE })
    expect((pdf.createAsset.mock.calls[0]?.[0] as Record<string, unknown>).asset_type).toBe('document')
  })

  it('没有挂载节点 → 不发 AS-40（如指标导入，不产生素材）', async () => {
    const harness = buildHarness()
    const result = await harness.uploader.upload(makeFile())

    expect(harness.calls).toEqual(['intent', 'put', 'completion'])
    expect(result.asset).toBeNull()
  })
})

describe('AS-40 失败：与「上传失败」区分开', () => {
  it('409 UNIQUE_CONFLICT → DuplicateAssetError（素材已存在，不是失败）', async () => {
    const harness = buildHarness(async () => {
      throw new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '该节点下已存在相同内容的素材',
        data: { reason: 'UNIQUE_CONFLICT' },
      })
    })

    const error = await harness.uploader
      .upload(makeFile(), { businessNodeId: ROOT_NODE })
      .catch((caught: unknown) => caught)

    expect(error).toBeInstanceOf(DuplicateAssetError)
    expect(describeUploadError(error)).toContain('未重复登记')
  })

  it('422 → AssetRegistrationError，文案说明「已上传但未登记」并保留 intent', async () => {
    const harness = buildHarness(async () => {
      throw new ApiError({
        kind: 'http',
        httpStatus: 422,
        code: 'E0001',
        message: '提交的内容有字段不符合要求',
      })
    })

    const error = await harness.uploader
      .upload(makeFile(), { businessNodeId: ROOT_NODE })
      .catch((caught: unknown) => caught)

    expect(error).toBeInstanceOf(AssetRegistrationError)
    expect((error as AssetRegistrationError).intentId).toBe('obj_1')
    const text = describeUploadError(error)
    expect(text).toContain('已上传')
    expect(text).toContain('素材未登记')
    // 不能误导用户重传字节
    expect(text).toContain('不必重新上传')
  })

  it('registerAsset 只发一个请求，可单独重试登记', async () => {
    const harness = buildHarness()
    const asset = await harness.uploader.registerAsset('obj_1', { businessNodeId: ROOT_NODE, mime: 'image/png' })

    expect(harness.calls).toEqual(['create-asset'])
    expect(asset.asset_id).toBe('ast_new')
    expect((harness.createAsset.mock.calls[0]?.[0] as Record<string, unknown>).upload_intent_id).toBe('obj_1')
  })
})
