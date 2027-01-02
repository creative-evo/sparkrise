/**
 * 上传登记后必须自动提交 AI 解析（`AS-16`）并轮询任务状态（`AI-03`）。
 *
 * 之前队列在 `AS-40` 之后停在 `awaiting-parse`，没有任何人发 ingest，
 * 素材永远 `pending`——界面写着「解析中」实际连任务都没建。这里钉住：
 * 1. 登记成功后自动 POST `/api/v1/ai/assets/ingest`（带幂等键与版本 id）；
 * 2. 轮询到 `ready` → 行进入 `parsed` 并通知页面刷新；
 * 3. 轮询到 `failed` → `parse-failed` 带上错误码；重试解析换新幂等键；
 * 4. 缺版本 id 时不发请求，直接报解析失败（不假装解析中）。
 */

import { describe, expect, it, vi } from 'vitest'

import { UPLOAD_ENDPOINTS } from '@/features/upload-asset/uploader'
import type { PutObjectFn } from '@/features/upload-asset/uploader'
import { useUploadQueue } from '@/features/upload-asset/useUploadQueue'
import type { AssetView, UploadIntentView } from '@/shared/api/types'

const SHA = 'c'.repeat(64)

function assetView(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'ast_new',
    library_id: 'lib-1',
    business_node_id: 'nod_root',
    category_id: null,
    asset_type: 'video',
    file_key: 'assets/x/clip.mp4',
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
    current_version_id: 'ver_1',
    revision: '1',
    created_at: '2027-01-02T00:00:00Z',
    updated_at: '2027-01-02T00:00:00Z',
    ...overrides,
  }
}

interface HarnessOptions {
  asset?: AssetView
  taskStatuses?: string[]
  failedErrorCode?: string
}

function buildQueue(options: HarnessOptions = {}) {
  const ingested: { body: Record<string, unknown>; key: string | undefined }[] = []
  const taskStatuses = [...(options.taskStatuses ?? ['parsing', 'ready'])]

  const post = vi.fn(async (path: string, body?: unknown, opts?: { idempotencyKey?: string | boolean }) => {
    if (path === UPLOAD_ENDPOINTS.intents) {
      return {
        upload_intent_id: 'obj_1',
        object_id: 'obj_1',
        object_key: 'objects/clip.mp4',
        upload_url: 'https://storage.example/1',
        expires_at: new Date(Date.now() + 600_000).toISOString(),
        content_type: 'video/mp4',
        max_bytes: 1024,
      } satisfies UploadIntentView
    }
    if (path.endsWith('/completion')) {
      return {
        upload_intent_id: 'obj_1',
        object_id: 'obj_1',
        status: 'ready',
        verified_source: 'head',
      }
    }
    if (path === UPLOAD_ENDPOINTS.assets) {
      return options.asset ?? assetView()
    }
    if (path === UPLOAD_ENDPOINTS.ingest) {
      ingested.push({
        body: (body ?? {}) as Record<string, unknown>,
        key: typeof opts?.idempotencyKey === 'string' ? opts.idempotencyKey : undefined,
      })
      return {
        task_id: `par_${ingested.length}`,
        run_id: `run_${ingested.length}`,
        owner_service: 'asset',
        status: 'queued',
        run_status: 'queued',
        asset_uid: 'ast_new',
        asset_id: 'ast_new',
        asset_version_id: 'ver_1',
        stages: ['probe'],
        status_url: '/api/v1/ai/tasks/par_1',
        events_url: '/api/v1/ai/tasks/par_1/events',
      }
    }
    throw new Error(`unexpected POST ${path}`)
  })

  const get = vi.fn(async (path: string) => {
    if (!path.startsWith('/api/v1/ai/tasks/')) {
      throw new Error(`unexpected GET ${path}`)
    }
    const status = taskStatuses.length > 1 ? (taskStatuses.shift() as string) : (taskStatuses[0] ?? 'ready')
    return {
      task_id: 'par_1',
      status,
      stage: status === 'ready' ? 'done' : 'probe',
      progress: status === 'ready' ? 100 : 40,
      error_code: status === 'failed' ? (options.failedErrorCode ?? 'transcript_empty') : null,
      retryable: false,
      degrade: null,
    }
  })

  const putObject = vi.fn(async () => ({ etag: 'etag-1', objectVersion: 'v1' }))
  const settled = vi.fn()

  const queue = useUploadQueue({
    api: { post, get } as unknown as Parameters<typeof useUploadQueue>[0]['api'],
    putObject: putObject as unknown as PutObjectFn,
    digest: async () => SHA,
    resolveBusinessNodeId: () => 'nod_root',
    parsePollIntervalMs: 1,
    parseMaxPollMs: 2000,
    onParseSettled: settled,
  })

  return { queue, ingested, get, settled, post, taskStatuses }
}

async function waitFor(check: () => boolean, timeoutMs = 1500): Promise<void> {
  const start = Date.now()
  while (!check()) {
    if (Date.now() - start > timeoutMs) {
      throw new Error('等待超时')
    }
    await new Promise((resolve) => setTimeout(resolve, 5))
  }
}

describe('上传登记后自动提交 AI 解析', () => {
  it('登记成功后发 ingest 并轮询到 parsed', async () => {
    const { queue, ingested, settled, get } = buildQueue()
    queue.addFiles([new File([new Uint8Array(8)], 'clip.mp4', { type: 'video/mp4' })])

    await waitFor(() => queue.rows[0]?.phase === 'parsed')

    expect(ingested).toHaveLength(1)
    expect(ingested[0]?.body).toEqual({ asset_version_id: 'ver_1' })
    expect(ingested[0]?.key).toBeTruthy()
    expect(queue.rows[0]?.parseTaskId).toBe('par_1')
    expect(queue.rows[0]?.parseProgress).toBe(100)
    expect(get).toHaveBeenCalled()
    expect(settled).toHaveBeenCalledWith('ast_new')
  })

  it('解析失败进入 parse-failed 并带错误码；重试解析换新幂等键', async () => {
    const { queue, ingested, taskStatuses } = buildQueue({
      taskStatuses: ['parsing', 'failed'],
      failedErrorCode: 'transcript_empty',
    })
    queue.addFiles([new File([new Uint8Array(8)], 'clip.mp4', { type: 'video/mp4' })])

    await waitFor(() => queue.rows[0]?.phase === 'parse-failed')
    expect(queue.rows[0]?.errorMessage).toContain('transcript_empty')

    // 重置任务状态为 ready 后重试解析：不重传文件，只重发 AS-16
    taskStatuses[0] = 'ready'
    queue.retry(queue.rows[0]!.id)
    await waitFor(() => (ingested.length === 2 ? queue.rows[0]?.phase === 'parsed' : false))

    expect(ingested).toHaveLength(2)
    expect(ingested[0]?.key).not.toBe(ingested[1]?.key)
    expect(ingested[1]?.body).toEqual({ asset_version_id: 'ver_1' })
  })

  it('素材没有登记版本时不发 ingest，直接报解析失败', async () => {
    const { queue, ingested } = buildQueue({ asset: assetView({ current_version_id: null }) })
    queue.addFiles([new File([new Uint8Array(8)], 'clip.mp4', { type: 'video/mp4' })])

    await waitFor(() => queue.rows[0]?.phase === 'parse-failed')

    expect(ingested).toHaveLength(0)
    expect(queue.rows[0]?.errorMessage).toContain('没有登记版本')
  })
})
