/**
 * `/edit` 整页重做后的契约级单测：钉住「做错就会静默改数据 / 悄悄扣钱」的事。
 *
 * 页面按原型重写了（`renderEdit` / `renderEditAside`），但这**六条**不能变：
 *
 * 1. 没有 `edit_id` 且没有已有版本时**不自动 POST**（只有按钮）
 * 2. 缺 `task_id` → 可恢复错误，**零请求**
 * 3. PATCH 409 → 显示冲突，**不自动重试**（patch 只发一次）
 * 4. 局部再生提交的 `parent_edit_revision` 是**当前看到的 revision**
 * 5. 没有报价（定价未配置）时**不能提交**再生
 * 6. 脏草稿离开 → 触发确认
 *
 * 另外钉住新的严格时间轴模型（`features/edit-version/timeline.ts`）：
 * `tracks` 在后端是 `list[Any]`，零 schema 校验，所以**写入形状必须由前端保证**。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type {
  EditRunAccepted,
  EditVersionSummary,
  EditVersionView,
  GenerationTaskDetail,
  RunSnapshot,
} from '@/shared/api/types'
import {
  appendSubtitle,
  describeTimelineDiff,
  formatTimecode,
  moveClipLater,
  parseSubtitles,
  parseTimeline,
  splitClip,
  timelineDuration,
  timelineStats,
  toTracksPayload,
} from '@/features/edit-version/timeline'
import type { Timeline } from '@/features/edit-version/timeline'
import EditingPage from '@/pages/editing/EditingPage.vue'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock

// ---------------------------------------------------------------------------
// 造数据
// ---------------------------------------------------------------------------

const TASK: GenerationTaskDetail = {
  task_id: 'task-1',
  workflow_run_id: 'run-1',
  content_id: 'cnt-1',
  mode: 'script_to_video',
  ratio: '9:16',
  voice: null,
  bgm: null,
  target_duration: 30,
  material_preference: 'real_first',
  avatar_id: null,
  knowledge_ids: [],
  status: 'ready',
  stage: 'render',
  progress: 100,
  error_code: null,
  audit_status: 'passed',
  billing_state: 'settled',
  cost_points: 12,
  artifact_id: 'art-1',
  script_revision_ref: 'scr-2',
  input_hash: 'in-hash',
  model_version_id: null,
  script_snapshot: {},
  source_snapshot: {},
  revision: '2',
  created_at: '2026-12-10T00:00:00Z',
  finished_at: null,
}

/** 规范形状（`parseTimeline` 认可的键）。 */
export function makeTracks(): unknown[] {
  return [
    {
      track_id: 'video-1',
      kind: 'video',
      clips: [
        { clip_id: 'c1', shot_id: 'shot-7', start_seconds: 0, duration_seconds: 4, label: '镜头1' },
        { clip_id: 'c2', shot_id: 'shot-8', start_seconds: 4, duration_seconds: 3.5, label: '镜头2' },
      ],
    },
    {
      track_id: 'audio-1',
      kind: 'audio',
      clips: [{ clip_id: 'a1', start_seconds: 0, duration_seconds: 7 }],
    },
  ]
}

function makeTimeline(): Timeline {
  const parsed = parseTimeline(makeTracks())
  if (!parsed.ok) {
    throw new Error(`fixture 不合法：${parsed.errors.join('；')}`)
  }
  return parsed.timeline
}

function makeVersion(overrides: Partial<EditVersionView> = {}): EditVersionView {
  return {
    edit_id: 'edit-1',
    task_id: 'task-1',
    version_no: 3,
    status: 'editing',
    is_draft: true,
    edited_script: null,
    tracks: makeTracks(),
    style_params: { ratio: '9:16' },
    subtitles: [{ text: '第一条字幕', start_seconds: 0, end_seconds: 3 }],
    voice: '自然女声',
    bgm: null,
    timeline_hash: 'a'.repeat(64),
    parent_edit_id: null,
    artifact_id: null,
    has_output: false,
    revision: '5',
    created_at: '2026-12-10T10:00:00Z',
    updated_at: '2026-12-10T10:00:00Z',
    ...overrides,
  }
}

function makeSummary(): EditVersionSummary {
  return {
    edit_id: 'edit-1',
    task_id: 'task-1',
    version_no: 3,
    status: 'editing',
    is_draft: true,
    parent_edit_id: null,
    timeline_hash: 'a'.repeat(64),
    artifact_id: null,
    created_at: '2026-12-10T10:00:00Z',
  }
}

const QUOTE = {
  quote_id: 'q-1',
  action: 'video.shot_regen',
  cost_points: 8,
  pricing_policy_id: 'policy-shot',
  input_hash: 'shot-hash',
  model_version_id: null,
  expires_at: '2026-12-10T10:05:00Z',
  signature: 'sig',
}

const REGEN_ACCEPTED: EditRunAccepted = {
  edit_id: 'edit-1',
  run_id: 'run-9',
  run_type: 'production.regen_shot',
  status: 'queued',
  accepted: true,
  note: '镜头重生成已受理；失败时保留原画面，不替换整版',
  owner_service: 'production',
  status_url: '/api/v1/production/runs/run-9',
  events_url: '/api/v1/production/runs/run-9/events',
}

const RUN_SNAPSHOT: RunSnapshot = {
  owner_service: 'production',
  run_id: 'run-9',
  status: 'running',
  run_type: 'production.regen_shot',
  stage: 'dispatch',
  progress: 40,
  last_event_seq: 3,
  revision: '2',
  error_code: null,
  terminal: false,
  created_at: '2026-12-10T10:00:00Z',
  updated_at: '2026-12-10T10:00:05Z',
}

interface PrimeOptions {
  versions?: EditVersionSummary[]
  version?: EditVersionView
}

function primeReads(options: PrimeOptions = {}): void {
  const versions = options.versions ?? [makeSummary()]
  const version = options.version ?? makeVersion()
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/production/generation-tasks/task-1') {
      return TASK
    }
    if (path === '/api/v1/production/edit-versions') {
      return { items: versions, next_cursor: null }
    }
    if (path === '/api/v1/production/edit-versions/edit-1') {
      return version
    }
    if (path.startsWith('/api/v1/production/runs/')) {
      return RUN_SNAPSHOT
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

async function mountPage(query: Record<string, string> = { task_id: 'task-1' }) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['content_edit']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div>home</div>' } },
      { path: '/edit', name: 'edit', component: EditingPage },
      { path: '/generate', name: 'generate', component: { template: '<div />' } },
      { path: '/products', name: 'products', component: { template: '<div />' } },
      { path: '/publish', name: 'publish', component: { template: '<div>publish</div>' } },
    ],
  })
  await router.push({ path: '/edit', query })
  await router.isReady()

  // 经 `<router-view>` 渲染：`onBeforeRouteLeave` 只在真实路由记录下生效
  const wrapper = mount(
    { template: '<router-view />' },
    { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] } },
  )
  await flushPromises()
  await flushPromises()
  return { wrapper, router }
}

type Wrapper = Awaited<ReturnType<typeof mountPage>>['wrapper']

function findButton(wrapper: Wrapper, text: string) {
  return wrapper.findAll('button').find((item) => item.text().includes(text))
}

/** 页签按钮（`.editor-tabs` 里） */
function tabButton(wrapper: Wrapper, text: string) {
  return wrapper.findAll('.editor-tabs button').find((item) => item.text().includes(text))
}

/** 面板里的动作按钮：排除页签与 chip */
function actionButton(wrapper: Wrapper, text: string) {
  return wrapper
    .findAll('button')
    .filter((item) => !item.element.closest('.editor-tabs') && !item.classes().includes('chip-btn'))
    .find((item) => item.text().includes(text))
}

/** 页头的确认按钮：未确认时是「确认成品 · 状态已就绪」，已确认时文案变「成品已就绪」。 */
function headerConfirmButton(wrapper: Wrapper) {
  return wrapper
    .findAll('.page-actions button')
    .find((item) => /确认成品|成品已就绪/.test(item.text()))
}

/** 造脏：改主字幕（时间轴 / 字幕是自动保存的那部分草稿） */
async function makeDirty(wrapper: Wrapper): Promise<void> {
  await tabButton(wrapper, '字幕')?.trigger('click')
  await flushPromises()
  const area = wrapper.find('textarea[aria-label="主字幕"]')
  expect(area.exists()).toBe(true)
  await area.setValue('改过的第一条字幕')
  await flushPromises()
}

const shotPosts = () =>
  postMock.mock.calls.filter((call) => String(call[0]).includes('shot-regeneration-requests'))

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  patchMock.mockReset()
  primeReads()
  vi.spyOn(window, 'confirm').mockImplementation(() => true)
})

// ---------------------------------------------------------------------------
// 严格时间轴模型
// ---------------------------------------------------------------------------

describe('时间轴：严格解析 + 规范写回', () => {
  it('规范形状解析出三条语义轨道，别名键被接受', () => {
    const parsed = parseTimeline([
      { track_id: 'v', kind: 'video', clips: [{ clip_id: 'c1', start: 0, duration: 4 }] },
      { track_id: 's', type: '字幕', clips: [] },
      { track_id: 'a', category: 'audio', clips: [{ clip_id: 'a1', start: 0, end_seconds: 6 }] },
    ])
    expect(parsed.ok).toBe(true)
    if (!parsed.ok) return
    expect(parsed.timeline.tracks.map((t) => t.kind)).toEqual(['video', 'subtitle', 'audio'])
    // end_seconds → duration
    expect(parsed.timeline.tracks[2]?.clips[0]?.duration_seconds).toBe(6)
  })

  it('解不出来的形状 → ok:false + 具体原因（页面据此禁用写操作）', () => {
    const bad = parseTimeline([
      { track_id: 'v', kind: 'overlay', clips: [] },
      { track_id: 'w', kind: 'video' },
      { track_id: 'x', kind: 'video', clips: [{ start_seconds: 0, duration_seconds: 1 }] },
    ])
    expect(bad.ok).toBe(false)
    if (bad.ok) return
    expect(bad.errors.join('\n')).toContain('无法识别')
    expect(bad.errors.join('\n')).toContain('缺少片段数组')
    expect(bad.errors.join('\n')).toContain('缺少 clip_id')
  })

  it('时长 ≤ 0 / 重叠 / 同类 id 重复 → 都拒绝', () => {
    const duration = parseTimeline([
      { track_id: 'v', kind: 'video', clips: [{ clip_id: 'c1', start_seconds: 0, duration_seconds: 0 }] },
    ])
    expect(duration.ok).toBe(false)
    if (!duration.ok) expect(duration.errors.join('\n')).toContain('时长缺失或不大于 0')

    const overlap = parseTimeline([
      {
        track_id: 'v',
        kind: 'video',
        clips: [
          { clip_id: 'c1', start_seconds: 0, duration_seconds: 5 },
          { clip_id: 'c2', start_seconds: 3, duration_seconds: 2 },
        ],
      },
    ])
    expect(overlap.ok).toBe(false)
    if (!overlap.ok) expect(overlap.errors.join('\n')).toContain('时间重叠')

    const dup = parseTimeline([
      {
        track_id: 'v',
        kind: 'video',
        clips: [
          { clip_id: 'c1', start_seconds: 0, duration_seconds: 1 },
          { clip_id: 'c1', start_seconds: 1, duration_seconds: 1 },
        ],
      },
    ])
    expect(dup.ok).toBe(false)
    if (!dup.ok) expect(dup.errors.join('\n')).toContain('重复')
  })

  it('写回只有白名单键（不把自由 JSON 塞进 tracks）', () => {
    const timeline = makeTimeline()
    const payload = toTracksPayload(timeline) as Array<Record<string, unknown>>
    expect(Object.keys(payload[0] ?? {}).sort()).toEqual(['clips', 'kind', 'track_id'])
    const clips = payload[0]?.clips as Array<Record<string, unknown>>
    expect(Object.keys(clips[0] ?? {}).sort()).toEqual([
      'asset_id',
      'clip_id',
      'duration_seconds',
      'label',
      'shot_id',
      'start_seconds',
    ])
    // 再解析一遍仍然合法（幂等）
    expect(parseTimeline(payload).ok).toBe(true)
  })

  it('统计 / 裁剪 / 调序 / 追加字幕都在本地改草稿', () => {
    const timeline = makeTimeline()
    expect(timelineStats(timeline)).toEqual({ trackCount: 2, clipCount: 3, durationSeconds: 7.5 })
    expect(timelineDuration(timeline)).toBe(7.5)

    const split = splitClip(timeline, { trackIndex: 0, clipIndex: 0 })
    expect(split?.tracks[0]?.clips).toHaveLength(3)
    expect(parseTimeline(toTracksPayload(split as Timeline)).ok).toBe(true)

    const moved = moveClipLater(timeline, { trackIndex: 0, clipIndex: 0 })
    expect(moved?.tracks[0]?.clips[0]?.clip_id).toBe('c2')
    // 调序后不能重叠，否则保存会被自己的校验拒掉
    expect(parseTimeline(toTracksPayload(moved as Timeline)).ok).toBe(true)

    const cues = appendSubtitle([{ cue_id: 'c', start_seconds: 0, end_seconds: 3, text: 'a' }], 7.5)
    expect(cues).toHaveLength(2)
    expect(cues[1]?.start_seconds).toBe(7.5)
  })

  it('字幕：裸字符串按 3 秒一条补齐时间段并给出 warning', () => {
    const parsed = parseSubtitles(['第一句', '第二句'], 30)
    expect(parsed.ok).toBe(true)
    if (!parsed.ok) return
    expect(parsed.cues).toHaveLength(2)
    expect(parsed.cues[1]?.start_seconds).toBe(3)
    expect(parsed.warnings.join('')).toContain('3 秒')
  })

  it('版本对比只说看得懂的差别', () => {
    const from = makeTimeline()
    const thinner: Timeline = { tracks: [{ track_id: 'video-1', kind: 'video', clips: [] }] }
    const lines = describeTimelineDiff(from, thinner)
    expect(lines.join('\n')).toContain('片段数')
    expect(describeTimelineDiff(from, from)[0]).toContain('结构一致')
  })

  it('刻度：30 秒 → 00:00/00:08/00:16/00:24/00:30', () => {
    const total = 30
    const ticks: number[] = []
    for (let at = 0; at < total; at += 8) ticks.push(at)
    ticks.push(total)
    expect(ticks.map(formatTimecode)).toEqual(['00:00', '00:08', '00:16', '00:24', '00:30'])
  })
})

// ---------------------------------------------------------------------------
// 入口与空态
// ---------------------------------------------------------------------------

describe('入口：不猜、不自动建版本', () => {
  it('缺 task_id → 照原型摆出剪辑台空台子 + 选任务入口，且零写请求', async () => {
    const { wrapper } = await mountPage({})
    const text = wrapper.text()

    // 不再是「缺 task_id」红框：原型 `renderEdit` 打开就是剪辑台
    expect(text).not.toContain('缺少 task_id')
    // 那句长解释（「剪辑台绑定一次生成任务…按任务寻址」）已按用户要求删掉
    expect(wrapper.find('[data-testid="edit-no-task-hint"]').exists()).toBe(false)
    expect(text).not.toContain('剪辑台绑定一次生成任务')
    // 原型里的两块结构都在（空轨道 + 编辑面板四个页签）
    const console_ = wrapper.find('[data-testid="edit-empty-console"]')
    expect(console_.exists()).toBe(true)
    expect(console_.text()).toContain('预览与时间轴')
    expect(console_.text()).toContain('暂无可预览的成片')
    expect(console_.text()).toContain('视频轨')
    expect(console_.text()).toContain('字幕轨')
    expect(console_.text()).toContain('音频轨')
    expect(console_.text()).toContain('裁剪片段')
    expect(text).toContain('编辑面板')
    for (const tab of ['参数', '字幕', '版本', '局部重生成']) {
      expect(text).toContain(tab)
    }

    // 只允许查「可选的生成任务」这一条读接口：编辑版本 / 任务详情都不许发，更不许写
    const paths = getMock.mock.calls.map((call) => call[0] as string)
    expect(paths.every((path) => path === '/api/v1/production/generation-tasks')).toBe(true)
    expect(paths.some((path) => path.includes('edit-versions'))).toBe(false)
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('选任务列表读真实生成任务，点「进入剪辑台」带上 task_id', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/production/generation-tasks') {
        return {
          items: [
            {
              task_id: 'task-77',
              content_id: 'cnt-1',
              mode: 'pure',
              ratio: '9:16',
              status: 'ready',
              progress: 100,
              cost_points: 60,
              artifact_id: 'ast-1',
              has_output: true,
              error_code: null,
              created_at: '2026-12-10T00:00:00Z',
              finished_at: null,
              revision: '1',
            },
          ],
          next_cursor: null,
        }
      }
      throw new Error(`unexpected GET ${path}`)
    })
    const { wrapper, router } = await mountPage({})
    await flushPromises()

    const list = wrapper.find('[data-testid="edit-pick-task"]')
    expect(list.text()).toContain('#task-77')
    await findButton(wrapper, '进入剪辑台')!.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/edit')
    expect(router.currentRoute.value.query.task_id).toBe('task-77')
    wrapper.unmount()
  })

  it('没有任何版本 → 只显示「创建第一个版本」，绝不自动 POST', async () => {
    primeReads({ versions: [] })
    const { wrapper } = await mountPage()
    expect(wrapper.text()).toContain('还没有编辑版本')
    expect(findButton(wrapper, '创建第一个版本')).toBeTruthy()
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('点「创建第一个版本」才发 POST，且带幂等键', async () => {
    primeReads({ versions: [] })
    postMock.mockResolvedValue(makeVersion({ version_no: 1, revision: '1' }))
    const { wrapper } = await mountPage()
    await findButton(wrapper, '创建第一个版本')?.trigger('click')
    await flushPromises()
    const calls = postMock.mock.calls.filter((call) => call[0] === '/api/v1/production/edit-versions')
    expect(calls).toHaveLength(1)
    expect(calls[0]?.[1]).toMatchObject({ task_id: 'task-1' })
    expect(calls[0]?.[2]?.idempotencyKey).toBeTruthy()
    wrapper.unmount()
  })

  it('已有版本时直接用最新一版（仍不 POST），并渲染原型的三条轨道', async () => {
    const { wrapper } = await mountPage()
    const text = wrapper.text()
    expect(text).toContain('预览与时间轴')
    expect(text).toContain('当前版本 v3')
    expect(text).toContain('已确认成品：否')
    expect(text).toContain('草稿自动保存')
    expect(wrapper.findAll('.timeline .clip').length).toBeGreaterThan(0)
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('深链 ?edit_id= 指向旧版本时，不被「最新一版」抢走', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/production/generation-tasks/task-1') return TASK
      if (path === '/api/v1/production/edit-versions') {
        return {
          items: [
            { ...makeSummary(), edit_id: 'edit-2', version_no: 2 },
            makeSummary(),
          ],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/production/edit-versions/edit-1') {
        return makeVersion({ edit_id: 'edit-1', version_no: 1 })
      }
      if (path === '/api/v1/production/edit-versions/edit-2') {
        return makeVersion({ edit_id: 'edit-2', version_no: 2, status: 'rendering' })
      }
      throw new Error(`unexpected GET ${path}`)
    })
    const { wrapper } = await mountPage({ task_id: 'task-1', edit_id: 'edit-1' })
    expect(wrapper.text()).toContain('当前版本 v1')
    expect(
      getMock.mock.calls.some((call) => call[0] === '/api/v1/production/edit-versions/edit-1'),
    ).toBe(true)
    wrapper.unmount()
  })

  it('无真实产物时预览是空态，不画假视频', async () => {
    const { wrapper } = await mountPage()
    expect(wrapper.find('.video-preview').text()).toContain('暂无可预览的成片')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 保存与冲突
// ---------------------------------------------------------------------------

describe('保存：If-Match + 409 不静默覆盖', () => {
  it('保存字幕带当前 revision 的 If-Match，成功写回', async () => {
    patchMock.mockResolvedValue(makeVersion({ revision: '6' }))
    const { wrapper } = await mountPage()
    await makeDirty(wrapper)
    await actionButton(wrapper, '保存字幕')?.trigger('click')
    await flushPromises()
    expect(patchMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = patchMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { headers: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/production/edit-versions/edit-1')
    expect(options.headers['If-Match']).toBe('5')
    expect(body.tracks).toBeTruthy()
    expect(body.subtitles).toBeTruthy()
    wrapper.unmount()
  })

  it('409 → 显示冲突与差异，patch 只发一次（不自动重试）', async () => {
    patchMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '编辑版本已被修改或不是 editing 状态',
        traceId: 'tr-409',
      }),
    )
    const { wrapper } = await mountPage()
    await makeDirty(wrapper)
    await actionButton(wrapper, '保存字幕')?.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(patchMock).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('此版本已被他人修改')
    expect(wrapper.text()).toContain('另存为新版本')
    expect(wrapper.text()).toContain('载入服务端版本')
    // 本地草稿没被服务端数据冲掉
    const area = wrapper.find('textarea[aria-label="主字幕"]')
    expect((area.element as HTMLTextAreaElement).value).toContain('改过的第一条字幕')
    wrapper.unmount()
  })

  it('冲突时「另存为新版本」带 parent_edit_id，不动原版本', async () => {
    patchMock.mockRejectedValue(
      new ApiError({ kind: 'http', httpStatus: 409, code: 'E0005', message: '冲突' }),
    )
    postMock.mockResolvedValue(makeVersion({ edit_id: 'edit-2', version_no: 4, revision: '1' }))
    const { wrapper } = await mountPage()
    await makeDirty(wrapper)
    await actionButton(wrapper, '保存字幕')?.trigger('click')
    await flushPromises()
    await flushPromises()

    await actionButton(wrapper, '另存为新版本')?.trigger('click')
    await flushPromises()
    const calls = postMock.mock.calls.filter((call) => call[0] === '/api/v1/production/edit-versions')
    expect(calls).toHaveLength(1)
    expect(calls[0]?.[1]).toMatchObject({ task_id: 'task-1', parent_edit_id: 'edit-1' })
    wrapper.unmount()
  })

  it('轨道形状无法识别 → 写操作禁用并写明原因', async () => {
    primeReads({
      version: makeVersion({
        tracks: [{ track_id: 'weird', kind: 'overlay', clips: [{ clip_id: 'x' }] }],
      }),
    })
    const { wrapper } = await mountPage()
    expect(wrapper.text()).toContain('轨道形状无法识别，写操作已禁用')
    // 视频轨是第一条轨道：识别失败时不应画出任何镜头片段
    expect(wrapper.findAll('.timeline .track').at(0)?.findAll('button.clip')).toHaveLength(0)
    expect(actionButton(wrapper, '裁剪片段')?.attributes('disabled')).toBeDefined()
    expect(actionButton(wrapper, '保存并重新生成')?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 确认成品（PR-06）
// ---------------------------------------------------------------------------

describe('确认成品：锁 revision + 指纹', () => {
  it('打开对话框 → 提交 PR-06 带 If-Match 与 input_hash，并读到 run 真实状态', async () => {
    postMock.mockResolvedValue({
      edit_id: 'edit-1',
      run_id: 'run-9',
      run_type: 'production.render_confirm',
      status: 'queued',
      accepted: true,
      note: '渲染已受理；审核通过后才登记为正式版本',
      owner_service: 'production',
      status_url: '/api/v1/production/runs/run-9',
      events_url: '/api/v1/production/runs/run-9/events',
    } satisfies EditRunAccepted)
    const { wrapper } = await mountPage()
    await findButton(wrapper, '确认成品')?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('确认 v3 进入渲染')
    await actionButton(wrapper, '确认并提交渲染')?.trigger('click')
    await flushPromises()
    await flushPromises()

    const call = postMock.mock.calls.find((item) => String(item[0]).includes('confirmation-requests'))
    expect(call).toBeTruthy()
    const [path, body, options] = call as [
      string,
      Record<string, unknown>,
      { headers: Record<string, string>; idempotencyKey?: string },
    ]
    expect(path).toBe('/api/v1/production/edit-versions/edit-1/confirmation-requests')
    expect(body.input_hash).toBe('a'.repeat(64))
    expect(options.headers['If-Match']).toBe('5')
    expect(options.idempotencyKey).toBeTruthy()
    // 202 只显示已受理 + run id + 真实状态
    expect(wrapper.text()).toContain('确认已受理')
    expect(wrapper.text()).toContain('执行中')
    wrapper.unmount()
  })

  it('未确认时不给「去分发」入口（不能让人以为没确认也能发）', async () => {
    const { wrapper } = await mountPage()
    expect(wrapper.text()).not.toContain('去分发')
    wrapper.unmount()
  })

  it('确认后「去分发 →」带真实 content_id（分发页可直接选中这一条）', async () => {
    postMock.mockResolvedValue({
      edit_id: 'edit-1',
      run_id: 'run-9',
      run_type: 'production.render_confirm',
      status: 'queued',
      accepted: true,
      note: '渲染已受理；审核通过后才登记为正式版本',
      owner_service: 'production',
      status_url: '/api/v1/production/runs/run-9',
      events_url: '/api/v1/production/runs/run-9/events',
    } satisfies EditRunAccepted)
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/production/generation-tasks/task-1') return TASK
      if (path === '/api/v1/production/edit-versions') {
        return { items: [makeSummary()], next_cursor: null }
      }
      if (path === '/api/v1/production/edit-versions/edit-1') {
        return makeVersion({ status: 'rendering', revision: '6' })
      }
      if (path.startsWith('/api/v1/production/runs/')) return RUN_SNAPSHOT
      throw new Error(`unexpected GET ${path}`)
    })
    const { wrapper } = await mountPage()
    await headerConfirmButton(wrapper)?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '确认并提交渲染')?.trigger('click')
    await flushPromises()
    await flushPromises()

    const links = wrapper.findAll('a').filter((item) => item.text().includes('去分发'))
    expect(links.length).toBeGreaterThanOrEqual(1)
    for (const link of links) {
      expect(link.attributes('href')).toBe('/publish?content_id=cnt-1')
    }
    // 提示里必须说清「受理 ≠ 出片」
    expect(wrapper.text()).toContain('只代表渲染请求已被受理')
    expect(wrapper.text()).toContain('还没有成片产物')
    wrapper.unmount()
  })

  it('取不到 content_id 时不拼 query（不能造出 content_id=undefined）', async () => {
    postMock.mockResolvedValue({
      edit_id: 'edit-1',
      run_id: 'run-9',
      run_type: 'production.render_confirm',
      status: 'queued',
      accepted: true,
      note: '渲染已受理；审核通过后才登记为正式版本',
      owner_service: 'production',
      status_url: '/api/v1/production/runs/run-9',
      events_url: '/api/v1/production/runs/run-9/events',
    } satisfies EditRunAccepted)
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/production/generation-tasks/task-1') {
        return { ...TASK, content_id: '' }
      }
      if (path === '/api/v1/production/edit-versions') {
        return { items: [makeSummary()], next_cursor: null }
      }
      if (path === '/api/v1/production/edit-versions/edit-1') {
        return makeVersion({ status: 'rendering', revision: '6' })
      }
      if (path.startsWith('/api/v1/production/runs/')) return RUN_SNAPSHOT
      throw new Error(`unexpected GET ${path}`)
    })
    const { wrapper } = await mountPage()
    await headerConfirmButton(wrapper)?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '确认并提交渲染')?.trigger('click')
    await flushPromises()
    await flushPromises()

    const links = wrapper.findAll('a').filter((item) => item.text().includes('去分发'))
    expect(links.length).toBeGreaterThanOrEqual(1)
    for (const link of links) {
      const href = link.attributes('href') ?? ''
      expect(href).toBe('/publish')
      expect(href).not.toContain('undefined')
    }
    wrapper.unmount()
  })

  it('确认成功后出现「去分发 →」并指向 /publish', async () => {
    postMock.mockResolvedValue({
      edit_id: 'edit-1',
      run_id: 'run-9',
      run_type: 'production.render_confirm',
      status: 'queued',
      accepted: true,
      note: '渲染已受理；审核通过后才登记为正式版本',
      owner_service: 'production',
      status_url: '/api/v1/production/runs/run-9',
      events_url: '/api/v1/production/runs/run-9/events',
    } satisfies EditRunAccepted)
    // 确认后服务端把版本打到 rendering（PR-06 的真实行为），重新读到的就是「已确认」
    primeReads({ version: makeVersion({ status: 'rendering', revision: '6' }) })
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/production/generation-tasks/task-1') return TASK
      if (path === '/api/v1/production/edit-versions') {
        return { items: [makeSummary()], next_cursor: null }
      }
      if (path === '/api/v1/production/edit-versions/edit-1') {
        return makeVersion({ status: 'rendering', revision: '6' })
      }
      if (path.startsWith('/api/v1/production/runs/')) return RUN_SNAPSHOT
      throw new Error(`unexpected GET ${path}`)
    })
    const { wrapper, router } = await mountPage()
    await findButton(wrapper, '确认成品')?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '确认并提交渲染')?.trigger('click')
    await flushPromises()
    await flushPromises()

    const link = wrapper.findAll('a').find((item) => item.text().includes('去分发'))
    expect(link).toBeTruthy()
    expect(link?.attributes('href')?.startsWith('/publish')).toBe(true)
    // 真的能导航过去（不是死链）
    await router.push('/publish')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/publish')
    wrapper.unmount()
  })

  it('有未保存改动时确认按钮禁用（确认的必须是看到的那份内容）', async () => {
    const { wrapper } = await mountPage()
    await makeDirty(wrapper)
    expect(findButton(wrapper, '确认成品')?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 局部再生 / 音频
// ---------------------------------------------------------------------------

describe('局部再生：父 revision 绑定 + 无报价不提交', () => {
  it('执行器未落地 → 即使取到报价，提交也禁用，一个再生请求都不发', async () => {
    postMock.mockImplementation(async (path: string) =>
      path === '/api/v1/account/points-quotes' ? QUOTE : REGEN_ACCEPTED,
    )
    const { wrapper } = await mountPage()
    await tabButton(wrapper, '局部重生成')?.trigger('click')
    await flushPromises()
    await wrapper.findAll('.timeline .clip')[0]?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '获取报价')?.trigger('click')
    await flushPromises()
    const submit = actionButton(wrapper, '局部重生成')
    expect(submit?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('后端尚未实现')
    await submit?.trigger('click')
    await flushPromises()
    expect(shotPosts()).toHaveLength(0)
    wrapper.unmount()
  })

  it('执行器未落地 → 提交按钮禁用，写明「后端尚未实现」', async () => {
    const { wrapper } = await mountPage()
    await tabButton(wrapper, '局部重生成')?.trigger('click')
    await flushPromises()
    await wrapper.findAll('.timeline .clip')[0]?.trigger('click')
    await flushPromises()
    const submit = actionButton(wrapper, '局部重生成')
    expect(submit?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('后端尚未实现')
    await submit?.trigger('click')
    await flushPromises()
    expect(shotPosts()).toHaveLength(0)
    wrapper.unmount()
  })

  it('报价 503 E0011 → 显示「该动作暂未开放（定价未配置）」，不提交', async () => {
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 503,
        code: 'E0011',
        message: '镜头重生成未配置动作定价，暂不发起供应商请求',
        data: { reason: 'POLICY_MISSING' },
      }),
    )
    const { wrapper } = await mountPage()
    await tabButton(wrapper, '局部重生成')?.trigger('click')
    await flushPromises()
    await wrapper.findAll('.timeline .clip')[0]?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '获取报价')?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('该动作暂未开放（定价未配置）')
    expect(actionButton(wrapper, '局部重生成')?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('点数功能关闭：0 点报价（points-disabled）不再当「定价未配置」拒掉', async () => {
    const zeroQuote = {
      ...QUOTE,
      cost_points: 0,
      pricing_policy_id: 'points-disabled',
      quote_id: 'quo-zero',
    }
    postMock.mockImplementation(async (path: string) =>
      path === '/api/v1/account/points-quotes' ? zeroQuote : REGEN_ACCEPTED,
    )
    const { wrapper } = await mountPage()
    await tabButton(wrapper, '局部重生成')?.trigger('click')
    await flushPromises()
    await wrapper.findAll('.timeline .clip')[0]?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '获取报价')?.trigger('click')
    await flushPromises()
    // 0 点报价被接受：不再显示「该动作暂未开放（定价未配置）」
    expect(wrapper.text()).not.toContain('该动作暂未开放（定价未配置）')
    wrapper.unmount()
  })

  it('音频重生成：点数关闭时 0 点报价不再当「定价未配置」', async () => {
    const zeroQuote = {
      ...QUOTE,
      action: 'video.audio_regen',
      cost_points: 0,
      pricing_policy_id: 'points-disabled',
      quote_id: 'quo-zero-audio',
    }
    postMock.mockImplementation(async (path: string) =>
      path === '/api/v1/account/points-quotes' ? zeroQuote : REGEN_ACCEPTED,
    )
    const { wrapper } = await mountPage()
    await tabButton(wrapper, '字幕')?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '重新生成配音')?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('该动作暂未开放（定价未配置）')
    wrapper.unmount()
  })

  it('音频重生成：报价未配置 → 显示原因，不发供应商请求', async () => {
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 503,
        code: 'E0011',
        message: '动作 video.audio_regen 未配置定价，暂不受理报价',
        data: { reason: 'POLICY_MISSING' },
      }),
    )
    const { wrapper } = await mountPage()
    await tabButton(wrapper, '字幕')?.trigger('click')
    await flushPromises()
    await actionButton(wrapper, '重新生成配音')?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('该动作暂未开放（定价未配置）')
    const posts = postMock.mock.calls.filter((call) =>
      String(call[0]).includes('audio-generation-requests'),
    )
    expect(posts).toHaveLength(0)
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 脏守卫
// ---------------------------------------------------------------------------

describe('脏草稿离开', () => {
  it('有未保存改动也直接离开，不弹确认（用户要求「离开页面不需要校验」）', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => false)
    const { wrapper, router } = await mountPage()
    await makeDirty(wrapper)
    await router.push('/')
    await flushPromises()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/')
    wrapper.unmount()
  })

  it('没有改动时离开不问', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockImplementation(() => true)
    const { wrapper, router } = await mountPage()
    await router.push('/')
    await flushPromises()
    expect(confirmSpy).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
