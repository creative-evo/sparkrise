/**
 * 63 号 P-W1 发布中心前端验收（F1~F6 前端侧 + 授权页多账号）。
 *
 * 覆盖：
 * - F1 范围与账号：同平台两账号各自独立草稿、不串写；scope/epoch 清草稿；0/1/20/21 项目标边界；
 *   账号分组保留全部账号（按 pa_id，不按平台首个）。
 * - F2 版本与费用：修改任一批准字段清除该目标确认 + 整批冻结；过期/未授权/无成品/DST 非法不打开确认、
 *   不发请求；`approval_input_hash` / `batch_input_hash` 与 Python `compute_batch_input_hash` 参考值一致。
 * - F3 一次提交：2 自动目标 + 1 手机辅助/导出目标 → 仅 1 次 DS-03（targets 长度 2、含 batch_input_hash/
 *   confirmed/target_key 稳定），响应乱序/缺项不误配；重复点击只 1 次 POST；超时重试复用同幂等键；
 *   纯导出只登记素材包、不调 DS-03。
 * - F4 证据与故障：unknown 只有查看/查单；submitted+unverified 不称已发布；public 才已公开；
 *   resend_allowed=false 无重试；retry_single_or_export + resend_allowed 才「重试此目标」（1 项）；
 *   不安全 published_url 不渲染成链接。
 * - F5 手机与助手：`scheduleToIsoInTz` 跨日/DST 边界；DS-06 202 的 session 显示到期时间、
 *   提示文件未生成、不展示/不保存 token。
 * - F6 容量与数据：按 batch_id 聚合；只对未终结任务限并发取 run；终态不取 run；换 scope 重建查询、清草稿；
 *     查看发布记录只需 publish（D2）。
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { nextTick, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { ApiError } from '@/shared/api/errors'
import type {
  ArtifactView,
  BusinessNodeView,
  ContentItemView,
  Page,
  PlanView,
  PlatformAccountView,
  PublishTargetV2,
  PublishTaskListResponse,
  PublishTaskView,
  RunSnapshot,
} from '@/shared/api/types'
import { queryClient } from '@/app/providers/query'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import {
  accountsByPlatform,
  maskAccountId,
} from '@/features/connect-platform'
import {
  approvalInputHashOf,
  computeBatchInputHash,
  getPublishRuns,
  groupTasksByBatch,
  isSafeExternalUrl,
  isTerminalTask,
  presentTask,
  scheduleToIsoInTz,
  sha256Hex,
  summarize,
  usePublishDraft,
} from '@/features/publish'
import { describeOutcome } from '@/features/schedule-publish'
import PublishingPage from '@/pages/publishing/PublishingPage.vue'
import AuthorizationHostPage from '@/pages/publishing/AuthorizationHostPage.vue'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  if (typeof proto.showModal !== 'function') {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

// ---------------------------------------------------------------------------
// fixtures（与 fe06a 同形；rev 7）
// ---------------------------------------------------------------------------

const PLAN = { plan_id: 'pln_1', status: 'confirmed', revision: '1' } as unknown as PlanView

const ROOT_NODE = {
  node_id: 'nod_1',
  library_id: 'lib-1',
  parent_node_id: null,
  node_type_code: 'root',
  display_name: '根',
  profile_kind: null,
  attributes: {},
  sort_order: 0,
  revision: '1',
  tree_revision: '1',
} as unknown as BusinessNodeView

const CONTENT = {
  content_id: 'cnt_1',
  plan_id: 'pln_1',
  schedule_date: '2026-12-18',
  content_type: 'video',
  title: '全网最好的冷萃咖啡',
  status: 'confirmed',
  current_script_revision_id: 'scr_1',
  confirmed_script_revision_id: 'scr_1',
  requires_reconfirmation: false,
  revision: '3',
  updated_at: '2026-12-12T10:00:00Z',
} as ContentItemView

const ARTIFACT = {
  artifact_id: 'art_1',
  library_id: 'lib-1',
  business_node_id: 'lib-1',
  content_id: 'cnt_1',
  task_id: 'ptk_1',
  version_no: 1,
  status: 'ready',
  archived: false,
  file_key: 'assets/art_1.mp4',
  cover_key: null,
  ai_label: true,
  model_version_id: null,
  producer_service: 'production',
  producer_run_id: 'run_p1',
  producer_attempt_id: null,
  edit_version_ref: null,
  object_id: 'obj_1',
  revision: '7',
  created_at: '2026-12-12T10:00:00Z',
  updated_at: '2026-12-12T10:00:00Z',
} as unknown as ArtifactView

const baseAccount = {
  auth_status: 'authorized',
  auth_expire: '2027-01-01T00:00:00Z',
  sync_frequency: 'daily',
  sync_status: 'normal',
  sync_time_of_day: '08:00',
  timezone: 'Asia/Shanghai',
  api_available: true,
  rpa_enabled: false,
  scopes: ['publish'],
  credential_version: 1,
  revision: '1',
  created_at: '2026-12-01T00:00:00Z',
} as Omit<PlatformAccountView, 'pa_id' | 'platform' | 'external_account_id'>

const DY1 = {
  ...baseAccount,
  pa_id: 'pa_dy_1',
  platform: 'douyin',
  external_account_id: 'dy_001',
  revision: '3',
} as PlatformAccountView

/** 同平台第二个账号（后端按创建倒序，两条都要展示与可选）。 */
const DY2 = {
  ...baseAccount,
  pa_id: 'pa_dy_2',
  platform: 'douyin',
  external_account_id: 'dy_002',
  revision: '9',
} as PlatformAccountView

/** 小红书当前走手机辅助（导出素材 + 手机端发布），不进 DS-03。 */
const XHS = {
  ...baseAccount,
  pa_id: 'pa_xhs_1',
  platform: 'xiaohongshu',
  external_account_id: 'xhs_001',
  api_available: false,
} as PlatformAccountView

/** 视频号无官方能力 → 仅导出。 */
const SHIPINHAO = {
  ...baseAccount,
  pa_id: 'pa_sph_1',
  platform: 'shipinhao',
  external_account_id: 'sph_001',
  api_available: false,
} as PlatformAccountView

const EXPIRED = {
  ...baseAccount,
  pa_id: 'pa_expired',
  platform: 'douyin',
  external_account_id: 'dy_exp',
  auth_expire: '2020-01-01T00:00:00Z',
} as PlatformAccountView

const REVOKED = {
  ...baseAccount,
  pa_id: 'pa_revoked',
  platform: 'douyin',
  external_account_id: 'dy_rev',
  auth_status: 'revoked',
  auth_expire: null,
} as PlatformAccountView

const RUN: RunSnapshot = {
  owner_service: 'distribution',
  run_id: 'run_1',
  status: 'dead',
  run_type: 'publish',
  stage: null,
  progress: 100,
  last_event_seq: 3,
  revision: '8',
  error_code: 'PortNotConfiguredError',
  terminal: true,
  created_at: '2026-12-12T14:48:51Z',
  updated_at: '2026-12-12T14:50:05Z',
}

const RUN_OK = { ...RUN, status: 'succeeded', error_code: null, terminal: true } as RunSnapshot

const makeTask = (overrides: Partial<PublishTaskView> = {}): PublishTaskView => ({
  publish_id: 'pub_1',
  platform: 'douyin',
  platform_account_id: 'pa_dy_1',
  content_id: 'cnt_1',
  batch_id: 'pb_1',
  title: '跑测发布',
  publish_command_id: 'pb_1:0:pa_dy_1',
  status: 'queued',
  outcome_state: 'unknown',
  artifact_id: 'art_1',
  artifact_revision: '7',
  revision: '1',
  published_url: null,
  error_code: null,
  workflow_run_id: 'run_1',
  created_at: '2026-12-12T14:48:51',
  ...overrides,
})

function runAcceptedTask(targetKey: string, accountId = targetKey) {
  return {
    target_key: targetKey,
    platform_account_id: accountId,
    artifact_ref: 'art_1:7',
    run: {
      owner_service: 'distribution',
      run_id: `run_${targetKey}`,
      command_id: `cmd:${targetKey}`,
      status_url: `/runs/run_${targetKey}`,
      events_url: `/runs/run_${targetKey}/events`,
      status: 'queued',
      revision: '1',
    },
  }
}

// ---------------------------------------------------------------------------
// 页面挂载工具
// ---------------------------------------------------------------------------

interface PrimeOptions {
  tasks?: PublishTaskView[]
  accounts?: PlatformAccountView[]
  artifacts?: ArtifactView[]
  content?: ContentItemView
  runs?: Record<string, RunSnapshot | null>
  capabilities?: string[]
  query?: Record<string, string>
  nextCursor?: string | null
}

function prime(options: PrimeOptions = {}): void {
  const currentTasks = options.tasks ?? []
  const list = (): PublishTaskListResponse => ({
    items: currentTasks,
    summary: {
      total: currentTasks.length,
      by_status: {},
      by_outcome: {},
      partial_success: false,
      resend_allowed: true,
    },
    next_cursor: options.nextCursor ?? null,
  })
  getMock.mockImplementation(async (path: string, opts?: { query?: Record<string, unknown> }) => {
    if (path === '/api/v1/plan/plans') {
      return { items: [PLAN], next_cursor: null } satisfies Page<PlanView>
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [options.content ?? CONTENT], next_cursor: null } satisfies Page<ContentItemView>
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: [ROOT_NODE], next_cursor: null } satisfies Page<BusinessNodeView>
    }
    if (path === '/api/v1/asset/artifacts') {
      return {
        items: options.artifacts ?? [ARTIFACT],
        next_cursor: null,
      } satisfies Page<ArtifactView>
    }
    if (path === '/api/v1/distribution/platform-accounts') {
      return { items: options.accounts ?? [DY1, DY2, XHS] }
    }
    if (path === '/api/v1/distribution/publish-tasks') {
      void opts?.query
      return list()
    }
    if (path.startsWith('/api/v1/distribution/runs/')) {
      const runId = path.split('/').pop() ?? ''
      if (options.runs && Object.prototype.hasOwnProperty.call(options.runs, runId)) {
        return options.runs[runId]
      }
      return RUN_OK
    }
    throw new Error(`unexpected path ${path}`)
  })
}

const buttonsByText = (root: { findAll: VueWrapper['findAll'] }, text: string) =>
  root.findAll('button').filter((btn) => btn.text() === text)

const openDialog = (wrapper: VueWrapper) =>
  wrapper.findAll('dialog').find((d) => d.attributes('open') !== undefined)

const accountRow = (wrapper: VueWrapper, paId: string) =>
  wrapper.find(`[data-testid="account-row"][data-pa-id="${paId}"]`)

async function checkAccount(wrapper: VueWrapper, paId: string): Promise<void> {
  await accountRow(wrapper, paId).find('input[type="checkbox"]').setValue(true)
  await flushPromises()
}

const submitButton = (wrapper: VueWrapper) =>
  wrapper.find('[data-testid="publish-submit"] button')

async function mountPage(options: PrimeOptions = {}) {
  prime(options)
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.accountId = 'acc-1'
  session.libraryId = 'lib-1'
  session.capabilities = options.capabilities ?? [
    'publish',
    'plan_manage',
    'data_view_export',
    'account_manage',
    'asset_manage',
  ]
  const context = useContextStore()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/publish', component: { template: '<div />' } },
      { path: '/edit', component: { template: '<div />' } },
      { path: '/auth', component: { template: '<div />' } },
    ],
  })
  await router.push({ path: '/', query: options.query ?? {} })
  await router.isReady()
  const wrapper = mount(PublishingPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, router, session, context }
}

const publishPostCalls = () =>
  postMock.mock.calls.filter((call) => call[0] === '/api/v1/distribution/publish-tasks')
const exportPostCalls = () =>
  postMock.mock.calls.filter((call) => call[0] === '/api/v1/asset/export-requests')

async function confirmReview(
  wrapper: VueWrapper,
  label: RegExp,
): Promise<ReturnType<VueWrapper['find']>> {
  await submitButton(wrapper).trigger('click')
  await flushPromises()
  const dialog = openDialog(wrapper)
  expect(dialog, '应打开最终确认弹窗').toBeTruthy()
  await dialog!.find('input[data-testid="review-ack"]').setValue(true)
  await flushPromises()
  const confirm = dialog!.findAll('button').find((btn) => label.test(btn.text()))
  expect(confirm, `应有按钮匹配 ${label}`).toBeTruthy()
  return confirm!
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  window.localStorage.clear()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

// ---------------------------------------------------------------------------
// 纯函数：摘要与 Python 参考值（实测，fixture 硬编码）
// ---------------------------------------------------------------------------

describe('F2 摘要与 Python compute_batch_input_hash 对齐', () => {
  const t1 = {
    target_key: 'pa_dy_1',
    platform_account_id: 'pa_dy_1',
    artifact_ref: 'art_1:3',
    caption: { title: '冷萃咖啡上市', description: '三条冷萃技巧', tags: ['咖啡', '冷萃'] },
    cover_ref: 'covers/1.png',
    ratio: '9:16',
    schedule_time: '2026-12-23T09:00:00+08:00',
    schedule_tz: 'Asia/Shanghai',
    approval_input_hash: 'af-111',
  } as PublishTargetV2
  const t2 = {
    target_key: 'pa_dy_2',
    platform_account_id: 'pa_dy_2',
    artifact_ref: 'art_1:3',
    caption: { title: 'Second', description: null, tags: [] },
    cover_ref: null,
    ratio: '9:16',
    schedule_time: null,
    schedule_tz: 'Asia/Shanghai',
    approval_input_hash: 'af-222',
  } as PublishTargetV2

  it('sha256Hex 与标准向量一致', () => {
    expect(sha256Hex('abc')).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    )
    expect(sha256Hex('')).toBe(
      'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    )
  })

  it('单目标/双目标/乱序：与 Python compute_batch_input_hash 输出逐字一致', () => {
    // 实测：backend/.venv python -c "compute_batch_input_hash([...])"
    expect(computeBatchInputHash([t1])).toBe(
      '636d807abbbdcf50a41ce90ae3fa4f625b8435be0ec194d89f9834ba4047a056',
    )
    expect(computeBatchInputHash([t1, t2])).toBe(
      'da7f403fa83cf0c8b19da1b8d10f20711015cd9abbb55bf2875a082109e53ce0',
    )
    // 排序后集合：输入顺序不影响摘要
    expect(computeBatchInputHash([t2, t1])).toBe(
      'da7f403fa83cf0c8b19da1b8d10f20711015cd9abbb55bf2875a082109e53ce0',
    )
  })

  it('UTC 规范化（偏移/毫秒/None/空正文）与 Python 一致', () => {
    const dst = { ...t1, schedule_time: '2026-03-08T03:30:00-04:00' }
    expect(computeBatchInputHash([dst])).toBe(
      '749531fb8d1927e5365871189db65735fe7a65a91977dbc01c839af967c43b6c',
    )
    const ms = { ...t1, schedule_time: '2026-12-23T01:00:00.500Z' }
    expect(computeBatchInputHash([ms])).toBe(
      '7d8c63fe9551f721f3f6a480f444969180d4b96672722911ae28fc542904fdfc',
    )
    const none = {
      ...t1,
      schedule_time: null,
      caption: { title: null, description: '', tags: ['a b', '中文'] },
    }
    expect(computeBatchInputHash([none])).toBe(
      'dc3398b0a101b4ecd0e7c5491aa634627420d531692e6455ab189cb0079d7395',
    )
  })

  it('草稿 buildTarget → approval_input_hash + batch_input_hash 与 Python 参考值一致', async () => {
    const accounts = ref<PlatformAccountView[]>([DY1])
    const draft = usePublishDraft({
      accounts,
      defaultDraft: () => ({ artifactId: 'art_1', artifactRevision: '3' }),
    })
    draft.toggleAccount('pa_dy_1')
    draft.updateDraft('pa_dy_1', {
      caption: { title: '冷萃咖啡上市', description: '三条冷萃技巧', tags: '咖啡，冷萃' },
      coverRef: 'covers/1.png',
      ratio: '9:16',
      mode: 'schedule',
      scheduleTime: '2026-12-23T09:00',
      scheduleTz: 'Asia/Shanghai',
    })
    expect(draft.targets.value).toHaveLength(1)
    const target = draft.targets.value[0]
    expect(target.artifact_ref).toBe('art_1:3')
    expect(target.schedule_time).toBe('2026-12-23T01:00:00.000Z')
    // approval_input_hash = FNV 指纹（TS/Python 同输入同输出；后端只存不重算）
    expect(target.approval_input_hash).toBe('37294f63ccfe65ed')
    // 实测 Python compute_batch_input_hash([该 target]) 的返回值
    expect(computeBatchInputHash([target])).toBe(
      '00a36ab5f69b9619f66c2aeee7f0a4631fb0efec0178e7f082ea202a0e16a0aa',
    )
    expect(draft.batchInputHash.value).toBe(
      '00a36ab5f69b9619f66c2aeee7f0a4631fb0efec0178e7f082ea202a0e16a0aa',
    )
    // approvalInputHashOf 覆盖完整文案/封面/时间：任一字段变，指纹必变
    const base = {
      targetKey: 'pa_dy_1',
      artifactRef: 'art_1:3',
      caption: { title: 'A', description: 'B', tags: ['t'] },
      coverRef: 'c.png',
      ratio: '9:16',
      scheduleTime: '2026-12-23T01:00:00Z',
      scheduleTz: 'Asia/Shanghai',
    }
    const h = approvalInputHashOf(base)
    expect(approvalInputHashOf({ ...base, caption: { ...base.caption, title: 'A2' } })).not.toBe(h)
    expect(approvalInputHashOf({ ...base, coverRef: 'other.png' })).not.toBe(h)
    expect(approvalInputHashOf({ ...base, scheduleTime: '2026-12-23T02:00:00Z' })).not.toBe(h)
    expect(approvalInputHashOf({ ...base, artifactRef: 'art_1:4' })).not.toBe(h)
  })
})

// ---------------------------------------------------------------------------
// F1 范围与账号（组合式纯状态）
// ---------------------------------------------------------------------------

describe('F1 多账号逐目标草稿：按 pa_id 隔离、按 scope 清空、0/1/20/21 边界', () => {
  function makeDraft(overrides: Partial<Parameters<typeof usePublishDraft>[0]> = {}) {
    const accounts = ref<PlatformAccountView[]>(overrides.accounts?.value ?? [DY1, DY2, XHS])
    const scope = ref('tenant-a:lib-1')
    const draft = usePublishDraft({
      accounts,
      scope: () => scope.value,
      defaultDraft: () => ({ artifactId: 'art_1', artifactRevision: '7' }),
      ...overrides,
    })
    return { accounts, scope, draft }
  }

  it('同平台两账号各自独立草稿，互不串写（标题/正文/封面/时间）', async () => {
    const { draft } = makeDraft()
    expect(draft.toggleAccount('pa_dy_1')).toBe(true)
    expect(draft.toggleAccount('pa_dy_2')).toBe(true)
    draft.updateDraft('pa_dy_1', {
      caption: { title: '一号标题', description: '一号正文', tags: '咖啡 冷萃' },
      coverRef: 'covers/1.png',
      mode: 'schedule',
      scheduleTime: '2026-12-23T09:00',
    })
    draft.updateDraft('pa_dy_2', {
      caption: { title: '二号标题', description: '二号正文', tags: '二号' },
      coverRef: 'covers/2.png',
      mode: 'now',
    })
    const targets = draft.targets.value
    expect(targets).toHaveLength(2)
    const [first, second] = targets
    expect(first.target_key).toBe('pa_dy_1')
    expect(first.platform_account_id).toBe('pa_dy_1')
    expect(first.caption.title).toBe('一号标题')
    expect(first.caption.description).toBe('一号正文')
    expect(first.caption.tags).toEqual(['咖啡', '冷萃'])
    expect(first.cover_ref).toBe('covers/1.png')
    expect(first.schedule_time).toBe('2026-12-23T01:00:00.000Z')
    expect(second.target_key).toBe('pa_dy_2')
    expect(second.caption.title).toBe('二号标题')
    expect(second.caption.description).toBe('二号正文')
    expect(second.cover_ref).toBe('covers/2.png')
    expect(second.schedule_time).toBeNull()
    // 两个目标的批准指纹不同
    expect(first.approval_input_hash).not.toBe(second.approval_input_hash)
    // 切换编辑焦点不改变草稿内容
    draft.setActivePaId('pa_dy_1')
    expect(draft.activeAccount.value?.pa_id).toBe('pa_dy_1')
    expect(draft.activeDraft.value.caption.title).toBe('一号标题')
  })

  it('切租户/scope（epoch）清空草稿、确认与冻结', async () => {
    const { draft, scope } = makeDraft()
    draft.toggleAccount('pa_dy_1')
    draft.updateDraft('pa_dy_1', { caption: { title: '旧租户标题' } })
    expect(draft.confirmAll()).toBe(true)
    expect(draft.freezeBatch()).not.toBeNull()
    expect(draft.isTargetConfirmed('pa_dy_1')).toBe(true)

    scope.value = 'tenant-b:lib-2'
    await nextTick()
    expect(draft.selectedCount.value).toBe(0)
    expect(Object.keys(draft.drafts.value)).toHaveLength(0)
    expect(draft.isTargetConfirmed('pa_dy_1')).toBe(false)
    expect(draft.batchFrozen.value).toBeNull()
    expect(draft.canReview.value).toBe(false)
  })

  it('0/1/20/21 项边界：0 不可提交、1/20 可、21 被拒', () => {
    const many = Array.from({ length: 21 }, (_, index) => ({
      ...DY1,
      pa_id: `pa_${index + 1}`,
      external_account_id: `dy_${index + 1}`,
    })) as PlatformAccountView[]
    const accounts = ref<PlatformAccountView[]>(many)
    const draft = usePublishDraft({
      accounts,
      defaultDraft: () => ({ artifactId: 'art_1', artifactRevision: '7' }),
    })
    // 0 项
    expect(draft.canReview.value).toBe(false)
    expect(draft.canConfirmBatch.value).toBe(false)
    expect(draft.confirmAll()).toBe(false)
    expect(draft.freezeBatch()).toBeNull()
    expect(draft.batchBlockers.value.join(' ')).toContain('至少选择一个')

    // 1 项
    expect(draft.toggleAccount('pa_1')).toBe(true)
    expect(draft.canReview.value).toBe(true)
    expect(draft.confirmAll()).toBe(true)
    expect(draft.canConfirmBatch.value).toBe(true)
    expect(draft.freezeBatch()).not.toBeNull()

    // 20 项
    for (let i = 2; i <= 20; i += 1) {
      expect(draft.toggleAccount(`pa_${i}`)).toBe(true)
    }
    expect(draft.selectedCount.value).toBe(20)
    expect(draft.canReview.value).toBe(true)
    // 第 21 项被拒（targets 1..20）
    expect(draft.toggleAccount('pa_21')).toBe(false)
    expect(draft.selectedCount.value).toBe(20)
    draft.updateDraft('pa_1', { caption: { title: 'x' } })
    expect(draft.confirmAll()).toBe(true)
    expect(draft.freezeBatch()?.targets).toHaveLength(20)
  })

  it('未授权/过期账号不可勾选（组合式也拒绝）', () => {
    const accounts = ref<PlatformAccountView[]>([DY1, EXPIRED, REVOKED])
    const draft = usePublishDraft({
      accounts,
      defaultDraft: () => ({ artifactId: 'art_1', artifactRevision: '7' }),
    })
    expect(draft.toggleAccount('pa_expired')).toBe(false)
    expect(draft.toggleAccount('pa_revoked')).toBe(false)
    expect(draft.toggleAccount('pa_missing')).toBe(false)
    expect(draft.selectedCount.value).toBe(0)
  })

  it('selectAllOfPlatform 选中同平台全部可用账号（不是只选首个）', () => {
    const accounts = ref<PlatformAccountView[]>([DY1, DY2, EXPIRED, XHS])
    const draft = usePublishDraft({
      accounts,
      defaultDraft: () => ({ artifactId: 'art_1', artifactRevision: '7' }),
    })
    draft.selectAllOfPlatform('douyin')
    expect(Array.from(draft.selectedPaIds.value).sort()).toEqual(['pa_dy_1', 'pa_dy_2'])
    draft.selectAllOfPlatform('douyin')
    expect(draft.selectedCount.value).toBe(0)
  })

  it('账号分组保留全部账号；标识脱敏；执行方式按平台/能力派生', () => {
    const grouped = accountsByPlatform([DY1, DY2, XHS, SHIPINHAO])
    expect(grouped.douyin.map((item) => item.pa_id)).toEqual(['pa_dy_1', 'pa_dy_2'])
    expect(grouped.xiaohongshu).toHaveLength(1)
    expect(maskAccountId('dy_001')).toBe('dy***01')
    expect(maskAccountId('x')).toBe('x***')
  })
})

// ---------------------------------------------------------------------------
// F2 批准字段变更 → 确认与冻结失效；阻塞项
// ---------------------------------------------------------------------------

describe('F2 修改任一批准字段 → 该目标确认清除 + 整批冻结失效', () => {
  function makeDraft(blockersOf?: (paId: string) => string[]) {
    const accounts = ref<PlatformAccountView[]>([DY1, DY2])
    const draft = usePublishDraft({
      accounts,
      blockersOf,
      defaultDraft: () => ({ artifactId: 'art_1', artifactRevision: '7' }),
    })
    draft.toggleAccount('pa_dy_1')
    draft.toggleAccount('pa_dy_2')
    return draft
  }

  it('标题/封面/时间/画幅/版本任一改动都会重置该目标确认并让 batchFrozen 失效', () => {
    const draft = makeDraft()
    const patches = [
      { caption: { title: '改标题' } },
      { caption: { description: '改正文' } },
      { caption: { tags: '新标签' } },
      { coverRef: 'covers/new.png' },
      { ratio: '16:9' },
      { artifactRevision: '8' },
      { mode: 'schedule' as const, scheduleTime: '2026-12-23T09:00' },
    ]
    for (const patch of patches) {
      expect(draft.confirmAll()).toBe(true)
      expect(draft.isTargetConfirmed('pa_dy_2')).toBe(true)
      const frozen = draft.freezeBatch()
      expect(frozen).not.toBeNull()
      expect(draft.updateDraft('pa_dy_2', patch)).toBe(true)
      // 被改的目标确认被清除；未改的目标保持（不得整批偷偷保留旧确认）
      expect(draft.isTargetConfirmed('pa_dy_2')).toBe(false)
      expect(draft.isTargetConfirmed('pa_dy_1')).toBe(true)
      expect(draft.batchFrozen.value).toBeNull()
      expect(draft.canConfirmBatch.value).toBe(false)
    }
  })

  it('未改动字段的 updateDraft 不会无意义清确认', () => {
    const draft = makeDraft()
    draft.confirmAll()
    expect(draft.updateDraft('pa_dy_1', { caption: { title: '' } })).toBe(false)
    expect(draft.isTargetConfirmed('pa_dy_1')).toBe(true)
  })

  it('有阻塞项（无成品/预检失败）→ canReview false、confirmAll/freezeBatch 被拒', () => {
    const draft = makeDraft((paId) => (paId === 'pa_dy_2' ? ['该内容还没有可外发的成品'] : []))
    expect(draft.canReview.value).toBe(false)
    expect(draft.confirmAll()).toBe(false)
    expect(draft.freezeBatch()).toBeNull()
    // 不只静默剔除阻塞目标：selected 仍含 2 项，整体阻断
    expect(draft.selectedCount.value).toBe(2)
    expect(draft.batchBlockers.value.join(' ')).toContain('可外发的成品')
  })

  it('冻结快照在草稿未变时复用同一幂等键；确认被清除后需重新确认才能冻结', () => {
    const draft = makeDraft()
    draft.confirmAll()
    const first = draft.freezeBatch()!
    const second = draft.freezeBatch()!
    expect(second.idempotencyKey).toBe(first.idempotencyKey)
    expect(second.commandId).toBe(first.commandId)
    expect(second.batchId).toBe(first.batchId)
    expect(second.batchInputHash).toBe(computeBatchInputHash(first.targets))
    draft.updateDraft('pa_dy_1', { caption: { title: '改了' } })
    // 旧冻结已失效；重新确认前不能冻结
    expect(draft.batchFrozen.value).toBeNull()
    draft.confirmAll()
    const third = draft.freezeBatch()!
    expect(third.idempotencyKey).not.toBe(first.idempotencyKey)
    expect(third.batchInputHash).not.toBe(first.batchInputHash)
  })
})

describe('F2 页面：过期/未授权/无成片/DST 非法 → 不打开确认、不 POST', () => {
  it('过期与已撤销账号勾选框禁用并给出原因', async () => {
    const { wrapper } = await mountPage({ accounts: [DY1, EXPIRED, REVOKED] })
    const expiredRow = accountRow(wrapper, 'pa_expired')
    const revokedRow = accountRow(wrapper, 'pa_revoked')
    expect(expiredRow.find('input[type="checkbox"]').attributes('disabled')).toBeDefined()
    expect(revokedRow.find('input[type="checkbox"]').attributes('disabled')).toBeDefined()
    expect(expiredRow.text()).toContain('授权已过期')
    expect(revokedRow.text()).toContain('已撤销授权')
    await expiredRow.find('input[type="checkbox"]').trigger('change')
    await flushPromises()
    expect(wrapper.find('.import-tabs').exists()).toBe(false)
    wrapper.unmount()
  })

  it('无成片/缺 publish 能力：不打开确认弹窗、不 POST', async () => {
    const noArtifact = await mountPage({ artifacts: [] })
    await checkAccount(noArtifact.wrapper, 'pa_dy_1')
    expect(submitButton(noArtifact.wrapper).attributes('disabled')).toBeDefined()
    await submitButton(noArtifact.wrapper).trigger('click')
    await flushPromises()
    expect(openDialog(noArtifact.wrapper)).toBeUndefined()
    expect(publishPostCalls()).toHaveLength(0)
    noArtifact.wrapper.unmount()

    const noPublish = await mountPage({ capabilities: ['asset_manage', 'data_view_export'] })
    expect(noPublish.wrapper.text()).toContain('没有发布权限')
    expect(publishPostCalls()).toHaveLength(0)
    noPublish.wrapper.unmount()
  })

  it('定时落在夏令时跳变不存在时刻 → 阻断提交并提示重新选择，不发请求', async () => {
    const { wrapper } = await mountPage({ accounts: [DY1] })
    await checkAccount(wrapper, 'pa_dy_1')
    await wrapper.findAll('.radio-line input[type="radio"]')[1].setValue(true)
    await flushPromises()
    const tz = wrapper.find('input[data-field="schedule-tz"]')
    await tz.setValue('America/New_York')
    await flushPromises()
    const when = wrapper.find('input[data-field="schedule-time"]')
    await when.setValue('2026-03-08T02:30')
    await flushPromises()
    expect(wrapper.find('[data-testid="schedule-preview"]').text()).toContain('不存在')
    expect(submitButton(wrapper).attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('夏令时跳变')
    await submitButton(wrapper).trigger('click')
    await flushPromises()
    expect(openDialog(wrapper)).toBeUndefined()
    expect(publishPostCalls()).toHaveLength(0)
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// F3 一次提交
// ---------------------------------------------------------------------------

describe('F3 一次提交：2 自动 + 1 手机辅助/导出 → 1 次 DS-03（targets 仅 2 项）', () => {
  function postImpl(options: { tasks?: unknown[] } = {}) {
    return async (path: string, body: Record<string, unknown>) => {
      if (path === '/api/v1/distribution/publish-tasks') {
        const targets = (body.targets as { target_key: string; platform_account_id: string }[]) ?? []
        return {
          batch_id: 'pb_round',
          tasks:
            options.tasks ??
            [...targets].reverse().map((target) => runAcceptedTask(target.target_key, target.platform_account_id)),
        }
      }
      if (path === '/api/v1/asset/export-requests') {
        return {
          record_id: 'exp_1',
          status: 'pending',
          accepted: true,
          idempotent: false,
          formats: body.formats,
        }
      }
      throw new Error(`unexpected post ${path}`)
    }
  }

  it('两次自动 + 一次导出：1 次 DS-03（targets 2 项、batch_input_hash/confirmed/target_key 稳定），按 target_key 关联回账号行', async () => {
    postMock.mockImplementation(postImpl())
    const { wrapper } = await mountPage({ accounts: [DY1, DY2, XHS] })

    await checkAccount(wrapper, 'pa_dy_1')
    await wrapper.find('input[data-field="title"]').setValue('抖音一号标题')
    await flushPromises()
    await checkAccount(wrapper, 'pa_dy_2')
    await wrapper.find('input[data-field="title"]').setValue('抖音二号标题')
    await flushPromises()
    await checkAccount(wrapper, 'pa_xhs_1')

    // 顶部/右侧显示「已选 N 个账号（抖音 2/2、小红书 1/1）」
    expect(wrapper.text()).toContain('已选 3 个账号')
    expect(wrapper.text()).toContain('抖音 2/2、小红书 1/1')

    await submitButton(wrapper).trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    expect(dialog.findAll('[data-testid="review-target"]')).toHaveLength(3)
    expect(dialog.find('[data-pa-id="pa_xhs_1"]').text()).toContain('手机辅助')
    expect(dialog.text()).toContain('将向 2 个账号提交作品，并为 1 个账号准备素材')
    const confirm = dialog.findAll('button').find((btn) => btn.text() === '确认提交 2 项并准备 1 份素材')
    expect(confirm).toBeTruthy()
    // 未勾选确认前点击不产生任何请求
    expect(confirm!.attributes('disabled')).toBeDefined()
    await confirm!.trigger('click')
    await flushPromises()
    expect(postMock.mock.calls).toHaveLength(0)

    await dialog.find('input[data-testid="review-ack"]').setValue(true)
    await flushPromises()
    await confirm!.trigger('click')
    await flushPromises()
    await flushPromises()

    // 仅 1 次 DS-03；targets 只含两个自动目标（导出/手机辅助目标不进 DS-03）
    const publishCalls = publishPostCalls()
    expect(publishCalls).toHaveLength(1)
    const body = publishCalls[0][1] as {
      targets: PublishTargetV2[]
      batch_input_hash: string
      confirmed: boolean
      command_id: string
      batch_id: string
    }
    expect(body.targets).toHaveLength(2)
    expect(body.confirmed).toBe(true)
    expect(body.batch_input_hash).toBe(computeBatchInputHash(body.targets))
    expect(body.targets.map((target) => target.target_key)).toEqual(['pa_dy_1', 'pa_dy_2'])
    // 两账号各自文案没有串写
    expect(body.targets[0].caption.title).toBe('抖音一号标题')
    expect(body.targets[1].caption.title).toBe('抖音二号标题')
    // 整批一个幂等键（= command_id）
    expect((publishCalls[0][2] as { idempotencyKey?: string }).idempotencyKey).toBe(body.command_id)

    // 素材包导出（AS-28）登记 1 次（手机辅助目标），不调用 DS-03
    expect(exportPostCalls()).toHaveLength(1)

    // 响应乱序（倒序）仍按 target_key 关联到正确账号行
    const row1 = accountRow(wrapper, 'pa_dy_1')
    const row2 = accountRow(wrapper, 'pa_dy_2')
    expect(row1.find('[data-testid="account-acceptance"]').text()).toContain('run run_pa_dy_1')
    expect(row2.find('[data-testid="account-acceptance"]').text()).toContain('run run_pa_dy_2')
    expect(wrapper.text()).toContain('已向 2 个自动目标提交发布请求')
    expect(wrapper.text()).toContain('素材包导出已登记')
    wrapper.unmount()
  })

  it('响应缺项/未知 key：不误配（缺项标「未返回受理回执」，未知 key 不落到别的账号）', async () => {
    postMock.mockImplementation(
      postImpl({
        tasks: [runAcceptedTask('pa_dy_2'), runAcceptedTask('pa_unknown')],
      }),
    )
    const { wrapper } = await mountPage({ accounts: [DY1, DY2] })
    await checkAccount(wrapper, 'pa_dy_1')
    await checkAccount(wrapper, 'pa_dy_2')
    const confirm = await confirmReview(wrapper, /确认提交 2 项/)
    await confirm.trigger('click')
    await flushPromises()
    await flushPromises()

    const row1 = accountRow(wrapper, 'pa_dy_1')
    const row2 = accountRow(wrapper, 'pa_dy_2')
    expect(row1.find('[data-testid="account-acceptance"]').text()).toContain('未返回受理回执')
    expect(row2.find('[data-testid="account-acceptance"]').text()).toContain('run run_pa_dy_2')
    // 未知 key 的 run 不会出现在页面任何账号行/横幅
    expect(wrapper.text()).not.toContain('run_pa_unknown')
    wrapper.unmount()
  })

  it('重复点击只发 1 次 POST', async () => {
    let resolvePost!: (value: unknown) => void
    const pending = new Promise((resolve) => {
      resolvePost = resolve
    })
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/distribution/publish-tasks') {
        return pending
      }
      if (path === '/api/v1/asset/export-requests') {
        return { record_id: 'exp_1', status: 'pending', accepted: true, idempotent: false, formats: ['mp4'] }
      }
      throw new Error(`unexpected post ${path}`)
    })
    const { wrapper } = await mountPage({ accounts: [DY1, DY2] })
    await checkAccount(wrapper, 'pa_dy_1')
    await checkAccount(wrapper, 'pa_dy_2')
    const confirm = await confirmReview(wrapper, /确认提交 2 项/)
    // 同一 tick 连点两次：第二次必须被提交锁挡住
    const first = confirm.trigger('click')
    const second = confirm.trigger('click')
    await Promise.resolve()
    await nextTick()
    await flushPromises()
    expect(publishPostCalls()).toHaveLength(1)
    resolvePost({ batch_id: 'pb_once', tasks: [runAcceptedTask('pa_dy_1'), runAcceptedTask('pa_dy_2')] })
    await Promise.all([first, second])
    await flushPromises()
    await flushPromises()
    expect(publishPostCalls()).toHaveLength(1)
    wrapper.unmount()
  })

  it('超时重试复用同一幂等键与同一 command_id / 同一批 targets', async () => {
    let calls = 0
    const keys: string[] = []
    const bodies: { command_id: string; targets: PublishTargetV2[]; batch_input_hash: string }[] = []
    postMock.mockImplementation(
      async (path: string, body: Record<string, unknown>, options?: { idempotencyKey?: string }) => {
        if (path === '/api/v1/distribution/publish-tasks') {
          calls += 1
          keys.push(options?.idempotencyKey ?? '')
          bodies.push(body as unknown as { command_id: string; targets: PublishTargetV2[]; batch_input_hash: string })
          if (calls === 1) {
            throw new ApiError({ kind: 'network', message: '请求超时，结果未知' })
          }
          const targets = body.targets as { target_key: string; platform_account_id: string }[]
          return {
            batch_id: body.batch_id as string,
            tasks: targets.map((target) => runAcceptedTask(target.target_key, target.platform_account_id)),
          }
        }
        if (path === '/api/v1/asset/export-requests') {
          return { record_id: 'exp_1', status: 'pending', accepted: true, idempotent: false, formats: ['mp4'] }
        }
        throw new Error(`unexpected post ${path}`)
      },
    )
    const { wrapper } = await mountPage({ accounts: [DY1, DY2] })
    await checkAccount(wrapper, 'pa_dy_1')
    await checkAccount(wrapper, 'pa_dy_2')
    const confirm = await confirmReview(wrapper, /确认提交 2 项/)
    await confirm.trigger('click')
    await flushPromises()
    await flushPromises()
    expect(publishPostCalls()).toHaveLength(1)
    // 失败后弹窗仍在，提示可用同一幂等键重试
    const dialog = openDialog(wrapper)
    expect(dialog).toBeTruthy()
    expect(dialog!.text()).toContain('同一幂等键重试')

    // 用户不改内容直接再点确认：复用同一冻结快照（同一幂等键/命令号/targets）
    const retryBtn = dialog!.findAll('button').find((btn) => btn.text().includes('确认提交 2 项'))
    expect(retryBtn).toBeTruthy()
    await retryBtn!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(publishPostCalls()).toHaveLength(2)
    expect(keys).toHaveLength(2)
    expect(keys[0]).toBe(keys[1])
    expect(bodies[0].command_id).toBe(bodies[1].command_id)
    expect(bodies[0].batch_input_hash).toBe(bodies[1].batch_input_hash)
    expect(bodies[0].targets).toEqual(bodies[1].targets)
    expect(openDialog(wrapper)).toBeUndefined()
    wrapper.unmount()
  })

  it('只有导出目标：按钮显示「生成素材包」，仅登记素材包导出，不调 DS-03', async () => {
    postMock.mockImplementation(postImpl())
    const { wrapper } = await mountPage({ accounts: [XHS, SHIPINHAO] })
    await checkAccount(wrapper, 'pa_xhs_1')
    await checkAccount(wrapper, 'pa_sph_1')
    expect(submitButton(wrapper).text()).toBe('生成素材包')

    await submitButton(wrapper).trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    expect(dialog.text()).toContain('将向 0 个账号提交作品，并为 2 个账号准备素材')
    await dialog.find('input[data-testid="review-ack"]').setValue(true)
    await flushPromises()
    const confirm = dialog.findAll('button').find((btn) => btn.text() === '生成素材包')
    expect(confirm).toBeTruthy()
    await confirm!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(publishPostCalls()).toHaveLength(0)
    expect(exportPostCalls()).toHaveLength(1)
    expect(wrapper.text()).toContain('素材包导出已登记')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// F4 证据与故障（派生状态 / 重试权限 / 链接安全）
// ---------------------------------------------------------------------------

describe('F4 按证据派生显示（presentTask / describeOutcome）', () => {
  const base = makeTask()

  it('submitted+unverified 不称已发布；under_review 审核中；public 才已公开', () => {
    const unverified = presentTask({
      ...base,
      outcome_state: 'confirmed',
      status: 'published',
      outbound_state: 'submitted',
      platform_state: 'unverified',
      next_action: 'check_receipt',
      progress_stage: 'finished',
    })
    expect(unverified.label).toBe('平台已接收，公开状态未核验')
    expect(unverified.label).not.toContain('已公开')
    expect(unverified.tone).toBe('ok')
    expect(unverified.actions).toEqual(['view'])

    const review = presentTask({
      ...base,
      outcome_state: 'confirmed',
      outbound_state: 'submitted',
      platform_state: 'under_review',
      next_action: 'wait',
      progress_stage: 'finished',
    })
    expect(review.label).toBe('审核中')

    const pub = presentTask({
      ...base,
      outcome_state: 'confirmed',
      status: 'published',
      outbound_state: 'submitted',
      platform_state: 'public',
      next_action: 'none',
      progress_stage: 'finished',
    })
    expect(pub.label).toBe('已公开')
    expect(pub.tone).toBe('ok')

    // 旧响应（无派生字段）confirmed 也不再叫「已确认发布」
    const legacy = presentTask({ ...base, outcome_state: 'confirmed', status: 'published' })
    expect(legacy.label).toBe('平台已接收，公开状态未核验')
    expect(legacy.label).not.toContain('已确认发布')
  })

  it('unknown 只有查看/查单（无重试、无转导出）；resend_allowed=false 无重试', () => {
    const unknown = presentTask({
      ...base,
      outcome_state: 'unknown',
      status: 'failed',
      outbound_state: 'unknown',
      platform_state: 'unverified',
      next_action: 'reconcile',
      resend_allowed: false,
      progress_stage: 'stopped',
    })
    expect(unknown.label).toBe('结果待核实，暂勿重复发布')
    expect(unknown.actions).toEqual(['view', 'reconcile'])
    expect(unknown.actions).not.toContain('retry')
    expect(unknown.canExport).toBe(false)

    const failedNoResend = presentTask({
      ...base,
      outcome_state: 'failed',
      status: 'failed',
      outbound_state: 'failed',
      platform_state: 'unverified',
      next_action: 'retry_single_or_export',
      resend_allowed: false,
      progress_stage: 'stopped',
    })
    expect(failedNoResend.actions).not.toContain('retry')
    expect(failedNoResend.canExport).toBe(true)

    const failedResend = presentTask({
      ...base,
      outcome_state: 'failed',
      status: 'failed',
      outbound_state: 'failed',
      platform_state: 'unverified',
      next_action: 'retry_single_or_export',
      resend_allowed: true,
      progress_stage: 'stopped',
    })
    expect(failedResend.actions).toContain('retry')
    expect(failedResend.label).toContain('未创建')

    const rejected = presentTask({
      ...base,
      outcome_state: 'rejected',
      status: 'failed',
      outbound_state: 'rejected',
      platform_state: 'unverified',
      next_action: 'retry_single_or_export',
      resend_allowed: true,
      error_code: 'PlatformRejected',
      progress_stage: 'stopped',
    })
    expect(rejected.label).toBe('平台拒收')
    expect(rejected.tone).toBe('bad')
    expect(rejected.note).toContain('平台明确拒收')
    expect(rejected.note).toContain('仅可重试此目标或转导出')
  })

  it('describeOutcome 与 D3 一致（不称已发布、unknown 不转导出）', () => {
    const confirmed = describeOutcome({ ...makeTask({ outcome_state: 'confirmed', status: 'published' }) })
    expect(confirmed.label).toBe('平台已接收，公开状态未核验')
    expect(confirmed.canExport).toBe(false)
    const unknown = describeOutcome({ ...makeTask({ outcome_state: 'unknown', status: 'failed' }) })
    expect(unknown.label).toBe('结果待核实，暂勿重复发布')
    expect(unknown.canReconcile).toBe(true)
    expect(unknown.canExport).toBe(false)
  })

  it('summarize / isPartialSuccess 基于新派生；isTerminalTask 只认终态阶段', () => {
    const done = makeTask({
      publish_id: 'p1',
      outbound_state: 'submitted',
      platform_state: 'unverified',
      next_action: 'check_receipt',
      progress_stage: 'finished',
    })
    const open = makeTask({
      publish_id: 'p2',
      platform_account_id: 'pa_dy_2',
      outbound_state: 'unknown',
      next_action: 'reconcile',
      resend_allowed: false,
      progress_stage: 'stopped',
    })
    expect(summarize([done, open])).toBe('1 平台已接收 / 1 待核实')
    expect(isTerminalTask(done)).toBe(true)
    expect(isTerminalTask(open)).toBe(true)
    expect(
      isTerminalTask(
        makeTask({ outbound_state: 'not_called', progress_stage: 'uploading', next_action: 'wait' }),
      ),
    ).toBe(false)
  })
})

describe('F4 页面：unknown 无重试；resend_allowed 控制重试；单目标重试 body 只含 1 项；外链安全', () => {
  const derivedTasks = () => [
    makeTask({
      publish_id: 'pub_sub',
      batch_id: 'pb_evidence',
      outcome_state: 'confirmed',
      status: 'published',
      outbound_state: 'submitted',
      platform_state: 'unverified',
      next_action: 'check_receipt',
      progress_stage: 'finished',
    }),
    makeTask({
      publish_id: 'pub_public',
      platform: 'kuaishou',
      platform_account_id: 'pa_ks_1',
      batch_id: 'pb_evidence',
      outcome_state: 'confirmed',
      status: 'published',
      outbound_state: 'submitted',
      platform_state: 'public',
      next_action: 'none',
      progress_stage: 'finished',
      published_url: 'https://www.kuaishou.com/short-video/1',
    }),
    makeTask({
      publish_id: 'pub_unknown',
      platform_account_id: 'pa_dy_2',
      batch_id: 'pb_evidence',
      outbound_state: 'unknown',
      platform_state: 'unverified',
      next_action: 'reconcile',
      resend_allowed: false,
      progress_stage: 'stopped',
    }),
    makeTask({
      publish_id: 'pub_noretry',
      platform_account_id: 'pa_dy_1',
      batch_id: 'pb_evidence',
      outbound_state: 'failed',
      platform_state: 'unverified',
      next_action: 'retry_single_or_export',
      resend_allowed: false,
      progress_stage: 'stopped',
    }),
    makeTask({
      publish_id: 'pub_retry',
      platform_account_id: 'pa_dy_2',
      batch_id: 'pb_evidence',
      outbound_state: 'failed',
      platform_state: 'unverified',
      next_action: 'retry_single_or_export',
      resend_allowed: true,
      progress_stage: 'stopped',
      title: '历史标题',
    }),
  ]

  it('各行只按派生字段给动作：unknown 仅查看/查单；无 resend_allowed 无重试；public 才已公开', async () => {
    const { wrapper } = await mountPage({
      accounts: [DY1, DY2],
      tasks: derivedTasks(),
    })
    const row = (id: string) => wrapper.find(`tr[data-publish-id="${id}"]`)
    expect(row('pub_sub').text()).toContain('平台已接收，公开状态未核验')
    expect(row('pub_sub').text()).not.toContain('已公开')
    expect(buttonsByText(row('pub_sub'), '重试此目标')).toHaveLength(0)
    expect(buttonsByText(row('pub_sub'), '转导出')).toHaveLength(0)

    expect(row('pub_public').text()).toContain('已公开')

    const unknownRow = row('pub_unknown')
    expect(unknownRow.text()).toContain('结果待核实，暂勿重复发布')
    expect(buttonsByText(unknownRow, '查看')).toHaveLength(1)
    expect(buttonsByText(unknownRow, '查单')).toHaveLength(1)
    expect(buttonsByText(unknownRow, '重试此目标')).toHaveLength(0)
    expect(buttonsByText(unknownRow, '转导出')).toHaveLength(0)

    const noRetryRow = row('pub_noretry')
    expect(buttonsByText(noRetryRow, '重试此目标')).toHaveLength(0)
    expect(buttonsByText(noRetryRow, '转导出')).toHaveLength(1)

    const retryRow = row('pub_retry')
    expect(buttonsByText(retryRow, '重试此目标')).toHaveLength(1)

    // 终态任务不取 run（没有未终结任务 → 不请求 /runs/）
    const runCalls = getMock.mock.calls.filter((call) =>
      String(call[0]).startsWith('/api/v1/distribution/runs/'),
    )
    expect(runCalls).toHaveLength(0)
    wrapper.unmount()
  })

  it('「重试此目标」请求 body 只含该 target 1 项（31 形状）', async () => {
    postMock.mockResolvedValue({ batch_id: 'pb_retry', tasks: [runAcceptedTask('pa_dy_2')] })
    const { wrapper } = await mountPage({ accounts: [DY1, DY2], tasks: derivedTasks() })
    const retryRow = wrapper.find('tr[data-publish-id="pub_retry"]')
    await buttonsByText(retryRow, '重试此目标')[0].trigger('click')
    await flushPromises()
    expect(publishPostCalls()).toHaveLength(0)

    const dialog = openDialog(wrapper)!
    await dialog.find('input[data-testid="retry-ack"]').setValue(true)
    await flushPromises()
    await buttonsByText(wrapper, '确认重试此目标')[0].trigger('click')
    await flushPromises()

    const calls = publishPostCalls()
    expect(calls).toHaveLength(1)
    const body = calls[0][1] as {
      confirmed: boolean
      targets: PublishTargetV2[]
      batch_input_hash: string
    }
    expect(body.confirmed).toBe(true)
    expect(body.targets).toHaveLength(1)
    expect(body.targets[0].target_key).toBe('pa_dy_2')
    expect(body.targets[0].platform_account_id).toBe('pa_dy_2')
    expect(body.targets[0].artifact_ref).toBe('art_1:7')
    expect(body.targets[0].caption.title).toBe('历史标题')
    expect(body.batch_input_hash).toBe(computeBatchInputHash(body.targets))
    wrapper.unmount()
  })

  it('published_url 只有安全 http(s) 才渲染成外链；javascript: 不渲染为链接', async () => {
    expect(isSafeExternalUrl('https://www.douyin.com/video/1')).toBe(true)
    expect(isSafeExternalUrl('http://example.com/x')).toBe(true)
    expect(isSafeExternalUrl('javascript:alert(1)')).toBe(false)
    expect(isSafeExternalUrl('data:text/html,<script>1</script>')).toBe(false)
    expect(isSafeExternalUrl('https://user:pass@example.com/')).toBe(false)
    expect(isSafeExternalUrl(null)).toBe(false)

    const bad = makeTask({
      publish_id: 'pub_xss',
      outcome_state: 'confirmed',
      status: 'published',
      outbound_state: 'submitted',
      platform_state: 'unverified',
      next_action: 'check_receipt',
      progress_stage: 'finished',
      published_url: 'javascript:alert(1)',
    })
    const good = makeTask({
      publish_id: 'pub_safe',
      platform_account_id: 'pa_dy_2',
      outcome_state: 'confirmed',
      status: 'published',
      outbound_state: 'submitted',
      platform_state: 'public',
      next_action: 'none',
      progress_stage: 'finished',
      published_url: 'https://www.douyin.com/video/abc',
    })
    const { wrapper } = await mountPage({ accounts: [DY1, DY2], tasks: [bad, good] })
    await buttonsByText(wrapper.find('tr[data-publish-id="pub_xss"]'), '查看')[0].trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    expect(dialog.find('a').exists()).toBe(false)
    expect(dialog.text()).toContain('未通过安全校验')
    wrapper.unmount()

    const second = await mountPage({ accounts: [DY1, DY2], tasks: [good] })
    await buttonsByText(second.wrapper.find('tr[data-publish-id="pub_safe"]'), '查看')[0].trigger('click')
    await flushPromises()
    const link = openDialog(second.wrapper)!.find('a')
    expect(link.exists()).toBe(true)
    expect(link.attributes('href')).toBe('https://www.douyin.com/video/abc')
    expect(link.attributes('rel')).toContain('noopener')
    expect(link.attributes('rel')).toContain('noreferrer')
    second.wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// F5 手机与助手：时区 + DS-06 会话
// ---------------------------------------------------------------------------

describe('F5 时区：scheduleToIsoInTz（不按浏览器时区猜）', () => {
  it('Asia/Shanghai 跨日与正常换算', () => {
    expect(scheduleToIsoInTz('2026-12-23T09:00', 'Asia/Shanghai')).toEqual({
      iso: '2026-12-23T01:00:00.000Z',
      error: null,
    })
    // 跨日：上海 2027-01-01 00:30 = UTC 2026-12-31 16:30
    expect(scheduleToIsoInTz('2027-01-01T00:30', 'Asia/Shanghai')).toEqual({
      iso: '2026-12-31T16:30:00.000Z',
      error: null,
    })
    expect(scheduleToIsoInTz('', 'Asia/Shanghai')).toEqual({ iso: null, error: null })
  })

  it('America/New_York 夏令时跳变与重叠', () => {
    // 2026-03-08 02:30 不存在（02:00 → 03:00）
    expect(scheduleToIsoInTz('2026-03-08T02:30', 'America/New_York')).toEqual({
      iso: null,
      error: 'dst_gap',
    })
    // 2026-11-01 01:30 出现两次（回拨）
    expect(scheduleToIsoInTz('2026-11-01T01:30', 'America/New_York')).toEqual({
      iso: null,
      error: 'dst_overlap',
    })
    // 跳变后 03:30 EDT(-04:00) = 07:30Z
    expect(scheduleToIsoInTz('2026-03-08T03:30', 'America/New_York')).toEqual({
      iso: '2026-03-08T07:30:00.000Z',
      error: null,
    })
    // 回拨后 02:30 EST(-05:00) = 07:30Z
    expect(scheduleToIsoInTz('2026-11-01T02:30', 'America/New_York')).toEqual({
      iso: '2026-11-01T07:30:00.000Z',
      error: null,
    })
  })

  it('非法时间/日历日期/时区 → invalid', () => {
    expect(scheduleToIsoInTz('2026-02-30T09:00', 'Asia/Shanghai').error).toBe('invalid')
    expect(scheduleToIsoInTz('not-a-time', 'Asia/Shanghai').error).toBe('invalid')
    expect(scheduleToIsoInTz('2026-12-23T09:00', 'Not/AZone').error).toBe('invalid')
  })
})

describe('F5 DS-06 202：session 显示到期倒计时、不伪造下载、不展示/不保存 token', () => {
  const exportable = () =>
    makeTask({
      publish_id: 'pub_export',
      outcome_state: 'failed',
      status: 'failed',
      outbound_state: 'failed',
      platform_state: 'unverified',
      next_action: 'retry_single_or_export',
      resend_allowed: true,
      progress_stage: 'stopped',
      artifact_revision: '7',
    })

  it('成功返回 session：显示 expires_at 与会话剩余，下载入口如实标注文件未生成', async () => {
    const expiresAt = new Date(Date.now() + 900_000).toISOString()
    postMock.mockImplementation(async (path: string, body: Record<string, unknown>) => {
      if (path === '/api/v1/distribution/publish-tasks/pub_export/manual-export-requests') {
        expect(body).toMatchObject({ artifact_revision: '7', format: 'zip' })
        return {
          publish_id: 'pub_export',
          mode: 'manual_export',
          status: 'queued',
          accepted: true,
          note: '已转导出（zip），文件由 asset 模块生成；导出不等于平台已发布',
          format: 'zip',
          session: { token: 'tok-secret-once', expires_at: expiresAt, ttl_seconds: 900 },
        }
      }
      throw new Error(`unexpected post ${path}`)
    })
    const { wrapper } = await mountPage({ accounts: [DY1], tasks: [exportable()] })
    await buttonsByText(wrapper, '转导出')[0].trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    await dialog.find('select').setValue('zip')
    await flushPromises()
    const confirm = buttonsByText(wrapper, '确认转导出')[0]
    await confirm.trigger('click')
    await flushPromises()

    const text = dialog.text()
    expect(text).toContain('导出已登记，文件由资产模块生成')
    expect(text).toContain('手机会话到期时间')
    const expiry = dialog.find('[data-testid="export-session-expires"]')
    expect(expiry.attributes('data-expires-at')).toBe(expiresAt)
    expect(text).toContain('会话剩余')
    // 旧后端形状没有 record_id：不渲染下载入口（下载走 record_id 轮询，见下一条用例）
    expect(text).not.toContain('下载素材文件')
    expect(text).not.toContain('文件尚未生成')
    // token 只返回一次：不渲染、不落 localStorage、不进日志
    expect(wrapper.text()).not.toContain('tok-secret-once')
    expect(window.localStorage.length).toBe(0)
    wrapper.unmount()
  })

  it('返回 record_id：轮询导出状态，completed 才给下载链接', async () => {
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/distribution/publish-tasks/pub_export/manual-export-requests') {
        return {
          publish_id: 'pub_export',
          mode: 'manual_export',
          status: 'queued',
          accepted: true,
          note: '已转导出（zip），文件由 asset 模块生成；导出不等于平台已发布',
          format: 'zip',
          record_id: 'exr_pub_export',
          session: null,
        }
      }
      throw new Error(`unexpected post ${path}`)
    })

    const { wrapper } = await mountPage({ accounts: [DY1], tasks: [exportable()] })
    // 覆盖 GET：描述路径返回 completed + 下载地址，其余委托 prime 的默认 handler
    const primeGet = getMock.getMockImplementation()!
    getMock.mockImplementation(
      async (path: string, opts?: { query?: Record<string, unknown> }) => {
        if (
          path ===
          '/api/v1/distribution/publish-tasks/pub_export/manual-export-requests/exr_pub_export'
        ) {
          return {
            publish_id: 'pub_export',
            record_id: 'exr_pub_export',
            status: 'completed',
            format: 'zip',
            size_bytes: 1234,
            download_url: 'https://dl.example/exr_pub_export',
            download_expires_at: new Date(Date.now() + 900_000).toISOString(),
          }
        }
        return primeGet(path, opts)
      },
    )

    await buttonsByText(wrapper, '转导出')[0].trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    await dialog.find('select').setValue('zip')
    await flushPromises()
    await buttonsByText(wrapper, '确认转导出')[0].trigger('click')
    await flushPromises()
    await flushPromises()

    const link = dialog.find('[data-testid="download-export-file"]')
    expect(link.exists()).toBe(true)
    expect(link.attributes('href')).toBe('https://dl.example/exr_pub_export')
    expect(dialog.text()).toContain('素材文件已生成')
    wrapper.unmount()
  })

  it('session 已过期：显示「会话已过期，请重新获取」且剩余归零', async () => {
    const past = new Date(Date.now() - 5_000).toISOString()
    postMock.mockResolvedValue({
      publish_id: 'pub_export',
      mode: 'manual_export',
      status: 'queued',
      accepted: true,
      note: '已转导出（mp4）',
      format: 'mp4',
      session: { token: 'tok-secret-once', expires_at: past, ttl_seconds: 900 },
    })
    const { wrapper } = await mountPage({ accounts: [DY1], tasks: [exportable()] })
    await buttonsByText(wrapper, '转导出')[0].trigger('click')
    await flushPromises()
    await buttonsByText(wrapper, '确认转导出')[0].trigger('click')
    await flushPromises()
    const text = openDialog(wrapper)!.text()
    expect(text).toContain('会话已过期，请重新获取')
    expect(text).not.toContain('tok-secret-once')
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// F5b AS-28 独立素材导出：登记后轮询状态，completed 才给下载链接
// ---------------------------------------------------------------------------

describe('AS-28 独立素材导出：登记后轮询，completed 才给下载链接', () => {
  it('登记后轮询：completed 亮下载链接', async () => {
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/export-requests') {
        return {
          record_id: 'exp_as28',
          status: 'pending',
          accepted: true,
          idempotent: false,
          formats: ['mp4'],
        }
      }
      throw new Error(`unexpected post ${path}`)
    })
    const { wrapper } = await mountPage({})
    // 覆盖 GET：描述路径返回 completed + 下载地址，其余委托 prime 的默认 handler
    const primeGet = getMock.getMockImplementation()!
    getMock.mockImplementation(
      async (path: string, opts?: { query?: Record<string, unknown> }) => {
        if (path === '/api/v1/asset/export-requests/exp_as28') {
          return {
            record_id: 'exp_as28',
            status: 'completed',
            formats: ['mp4'],
            size_bytes: 2048,
            download_url: 'https://dl.example/exp_as28',
            download_expires_at: new Date(Date.now() + 900_000).toISOString(),
          }
        }
        return primeGet(path, opts)
      },
    )

    await buttonsByText(wrapper, '导出 MP4')[0].trigger('click')
    await flushPromises()
    await flushPromises()

    const box = wrapper.find('[data-testid="asset-export-status"]')
    expect(box.exists()).toBe(true)
    const link = box.find('[data-testid="download-asset-export-file"]')
    expect(link.exists()).toBe(true)
    expect(link.attributes('href')).toBe('https://dl.example/exp_as28')
    expect(box.text()).toContain('素材包已生成')
    expect(exportPostCalls()).toHaveLength(1)
    wrapper.unmount()
  })

  it('pending 只显示生成中，不伪造下载链接', async () => {
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/export-requests') {
        return {
          record_id: 'exp_as28',
          status: 'pending',
          accepted: true,
          idempotent: false,
          formats: ['mp4'],
        }
      }
      throw new Error(`unexpected post ${path}`)
    })
    const { wrapper } = await mountPage({})
    // 覆盖 GET：描述路径持续返回 pending，断言不伪造下载链接
    const primeGet = getMock.getMockImplementation()!
    getMock.mockImplementation(
      async (path: string, opts?: { query?: Record<string, unknown> }) => {
        if (path === '/api/v1/asset/export-requests/exp_as28') {
          return { record_id: 'exp_as28', status: 'pending', formats: ['mp4'] }
        }
        return primeGet(path, opts)
      },
    )

    await buttonsByText(wrapper, '导出 MP4')[0].trigger('click')
    await flushPromises()

    const box = wrapper.find('[data-testid="asset-export-status"]')
    expect(box.exists()).toBe(true)
    expect(box.text()).toContain('素材包正在后台生成')
    expect(box.find('[data-testid="download-asset-export-file"]').exists()).toBe(false)
    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// F6 容量与数据：批次聚合、限并发、终态停止、换 scope / 权限变化
// ---------------------------------------------------------------------------

describe('F6 批次聚合与轮询终止', () => {
  it('按 batch_id 分组（新批次在上）；分页未取完显示「已加载」与总数未知', async () => {
    const tasks = [
      makeTask({
        publish_id: 'pub_old_1',
        batch_id: 'pb_old',
        created_at: '2026-12-10T10:00:00',
        outcome_state: 'confirmed',
        outbound_state: 'submitted',
        platform_state: 'unverified',
        next_action: 'check_receipt',
        progress_stage: 'finished',
      }),
      makeTask({
        publish_id: 'pub_old_2',
        platform_account_id: 'pa_dy_2',
        batch_id: 'pb_old',
        created_at: '2026-12-10T10:00:01',
        outbound_state: 'unknown',
        next_action: 'reconcile',
        resend_allowed: false,
        progress_stage: 'stopped',
      }),
      makeTask({
        publish_id: 'pub_new_1',
        batch_id: 'pb_new',
        created_at: '2026-12-15T10:00:00',
        outbound_state: 'not_called',
        progress_stage: 'scheduled',
        next_action: 'wait',
      }),
    ]
    const { wrapper } = await mountPage({ accounts: [DY1, DY2], tasks })
    const groups = wrapper.findAll('[data-testid="batch-group"]')
    expect(groups).toHaveLength(2)
    expect(groups.map((g) => g.attributes('data-batch-id'))).toEqual(['pb_new', 'pb_old'])
    expect(groups[1].findAll('tr[data-publish-id]')).toHaveLength(2)
    expect(wrapper.find('[data-testid="history-loaded"]').text()).toContain('已加载 3 条 · 2 个批次')
    expect(wrapper.text()).toContain('部分成功')
    wrapper.unmount()
  })

  it('分页未取完：显示「已加载」+ 总数未知 + 加载更多入口', async () => {
    const { wrapper } = await mountPage({
      accounts: [DY1],
      tasks: [
        makeTask({
          publish_id: 'pub_page_1',
          outbound_state: 'submitted',
          platform_state: 'unverified',
          next_action: 'check_receipt',
          progress_stage: 'finished',
        }),
      ],
      nextCursor: 'cur_next',
    })
    const loaded = wrapper.find('[data-testid="history-loaded"]').text()
    expect(loaded).toContain('已加载 1 条')
    expect(loaded).toContain('分页未取完，总数未知')
    expect(buttonsByText(wrapper, '加载更多')).toHaveLength(1)
    wrapper.unmount()
  })

  it('只对未终结任务取 run；终态任务不请求 /runs/；换 scope 重建查询并清草稿', async () => {
    prime({
      accounts: [DY1, DY2],
      tasks: [
        makeTask({
          publish_id: 'pub_done',
          workflow_run_id: 'run_done',
          batch_id: 'pb_runs',
          outbound_state: 'submitted',
          platform_state: 'unverified',
          next_action: 'check_receipt',
          progress_stage: 'finished',
        }),
        makeTask({
          publish_id: 'pub_open',
          platform_account_id: 'pa_dy_2',
          workflow_run_id: 'run_open',
          batch_id: 'pb_runs',
          outbound_state: 'not_called',
          progress_stage: 'uploading',
          next_action: 'wait',
        }),
      ],
      runs: {
        run_open: { ...RUN, run_id: 'run_open', status: 'running', terminal: false, error_code: null },
      },
    })
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.status = 'authenticated'
    session.tenantId = 'tenant-1'
    session.accountId = 'acc-1'
    session.libraryId = 'lib-1'
    session.capabilities = ['publish', 'plan_manage', 'account_manage', 'asset_manage']
    const context = useContextStore()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/auth', component: { template: '<div />' } },
        { path: '/edit', component: { template: '<div />' } },
      ],
    })
    await router.push('/')
    await router.isReady()
    const wrapper = mount(PublishingPage, {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await flushPromises()

    // D2：没有 data_view_export 也能查看发布记录
    expect(wrapper.find('[data-testid="publish-history"]').text()).toContain('已加载 2 条')
    const runPaths = () =>
      getMock.mock.calls
        .map((call) => String(call[0]))
        .filter((path) => path.startsWith('/api/v1/distribution/runs/'))
    expect(runPaths()).toEqual(['/api/v1/distribution/runs/run_open'])

    // F1：页面选中账号并编辑后，scope/epoch 变化清空草稿与选中
    await checkAccount(wrapper, 'pa_dy_1')
    expect(wrapper.find('.import-tabs').exists()).toBe(true)
    // 切范围：旧查询键失效、草稿清空、不再轮询旧 run（只查当前 scope）
    context.epoch += 1
    await nextTick()
    await flushPromises()
    await flushPromises()
    expect(wrapper.find('.import-tabs').exists()).toBe(false)
    expect(accountRow(wrapper, 'pa_dy_1').find('input[type="checkbox"]').element).toHaveProperty(
      'checked',
      false,
    )
    wrapper.unmount()
  })

  it('终态快照使 refetchInterval 停止：run 返回 terminal 后不再轮询', async () => {
    vi.useFakeTimers()
    try {
      prime({
        accounts: [DY1],
        tasks: [
          makeTask({
            publish_id: 'pub_open',
            workflow_run_id: 'run_open',
            outbound_state: 'not_called',
            progress_stage: 'uploading',
            next_action: 'wait',
          }),
        ],
        // run 已终结（dead，无错误码）→ 第一次取到后应停止轮询
        runs: { run_open: { ...RUN, run_id: 'run_open', status: 'dead', terminal: true, error_code: null } },
      })
      const pinia = createPinia()
      setActivePinia(pinia)
      const session = useSessionStore()
      session.authenticated = true
      session.status = 'authenticated'
      session.tenantId = 'tenant-1'
      session.accountId = 'acc-1'
      session.libraryId = 'lib-1'
      session.capabilities = ['publish', 'plan_manage', 'asset_manage']
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [
          { path: '/', component: { template: '<div />' } },
          { path: '/auth', component: { template: '<div />' } },
          { path: '/edit', component: { template: '<div />' } },
        ],
      })
      await router.push('/')
      await router.isReady()
      const wrapper = mount(PublishingPage, {
        global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
      })
      await vi.advanceTimersByTimeAsync(50)
      await flushPromises()
      const countRuns = () =>
        getMock.mock.calls.filter((call) =>
          String(call[0]).startsWith('/api/v1/distribution/runs/'),
        ).length
      const first = countRuns()
      expect(first).toBeGreaterThanOrEqual(1)
      await vi.advanceTimersByTimeAsync(12_000)
      await flushPromises()
      expect(countRuns()).toBe(first)
      wrapper.unmount()
      await vi.advanceTimersByTimeAsync(12_000)
      expect(countRuns()).toBe(first)
    } finally {
      vi.useRealTimers()
    }
  })

  it('getPublishRuns 限并发（≤4，默认 4 / 可指定 2）且单个失败不影响其它行', async () => {
    let inFlight = 0
    let maxInFlight = 0
    getMock.mockImplementation(async (path: string) => {
      inFlight += 1
      maxInFlight = Math.max(maxInFlight, inFlight)
      await new Promise((resolve) => setTimeout(resolve, 5))
      inFlight -= 1
      const runId = path.split('/').pop() ?? ''
      if (runId === 'run_bad') {
        throw new Error('boom')
      }
      return { ...RUN_OK, run_id: runId }
    })
    const result = await getPublishRuns(
      ['r1', 'r2', 'r3', 'r4', 'r5', 'run_bad', 'r1'],
      undefined,
      2,
    )
    expect(maxInFlight).toBeLessThanOrEqual(2)
    expect(Object.keys(result).sort()).toEqual(['r1', 'r2', 'r3', 'r4', 'r5', 'run_bad'])
    expect(result.r1?.run_id).toBe('r1')
    expect(result.run_bad).toBeNull()
  })

  it('groupTasksByBatch 纯函数：按批次分组、组内保序、批次按最新时间倒序', () => {
    const unknownView = {
      outbound_state: 'unknown' as const,
      next_action: 'reconcile' as const,
      resend_allowed: false,
      progress_stage: 'stopped' as const,
    }
    const groups = groupTasksByBatch([
      makeTask({ publish_id: 'a', batch_id: 'pb_a', created_at: '2026-12-01T00:00:00', ...unknownView }),
      makeTask({ publish_id: 'b', batch_id: 'pb_b', created_at: '2026-12-03T00:00:00', ...unknownView }),
      makeTask({ publish_id: 'c', batch_id: 'pb_a', created_at: '2026-12-02T00:00:00', ...unknownView }),
    ])
    expect(groups.map((g) => g.batchId)).toEqual(['pb_b', 'pb_a'])
    expect(groups[1].tasks.map((t) => t.publish_id)).toEqual(['a', 'c'])
    expect(groups[0].summary).toBe('0 平台已接收 / 1 待核实')
  })
})

// ---------------------------------------------------------------------------
// 授权管理页 /auth：同平台多账号全量展示 + 精确按 pa_id 撤权/续权
// ---------------------------------------------------------------------------

describe('授权管理页（/auth）：同平台多账号全部展示，按 pa_id 精确操作', () => {
  async function mountAuth(options: PrimeOptions = {}) {
    prime({ accounts: [DY1, DY2, XHS], ...options })
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.status = 'authenticated'
    session.tenantId = 'tenant-1'
    session.accountId = 'acc-1'
    session.libraryId = 'lib-1'
    session.capabilities = ['publish', 'account_manage']
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/auth', component: AuthorizationHostPage },
      ],
    })
    await router.push('/auth')
    await router.isReady()
    const wrapper = mount(AuthorizationHostPage, {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
      attachTo: document.body,
    })
    await flushPromises()
    await flushPromises()
    return { wrapper }
  }

  it('抖音卡片列出两个账号（不只首个），并带各自的精确操作入口', async () => {
    const { wrapper } = await mountAuth()
    expect(wrapper.findAll('.auth-card')).toHaveLength(7)
    const douyinCard = wrapper.find('.auth-card[data-platform-card="douyin"]')
    expect(douyinCard.find('.auth-acct[data-pa-id="pa_dy_1"]').exists()).toBe(true)
    expect(douyinCard.find('.auth-acct[data-pa-id="pa_dy_2"]').exists()).toBe(true)
    expect(douyinCard.text()).toContain('dy***01')
    expect(douyinCard.text()).toContain('dy***02')
    expect(douyinCard.text()).toContain('自动提交')
    expect(douyinCard.find('[data-manage-pa="pa_dy_2"]').exists()).toBe(true)
    expect(douyinCard.find('[data-renew-pa="pa_dy_2"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('精确选择第二个账号撤权：撤销请求打到 pa_dy_2，If-Match 用它的 revision', async () => {
    postMock.mockResolvedValue({
      pa_id: 'pa_dy_2',
      auth_status: 'revoked',
      accepted: true,
      note: '已撤销 pa_dy_2',
    })
    const { wrapper } = await mountAuth()
    await wrapper.find('[data-manage-pa="pa_dy_2"]').trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    expect(dialog.text()).toContain('抖音 已登记账号（2）')
    const item2 = dialog.find('.auth__item[data-pa-id="pa_dy_2"]')
    expect(item2.exists()).toBe(true)
    expect(dialog.find('.auth__item[data-pa-id="pa_dy_1"]').exists()).toBe(true)

    await item2.findAll('button').find((btn) => btn.text() === '撤销授权')!.trigger('click')
    await flushPromises()
    const confirm = item2.findAll('button').find((btn) => btn.text() === '确认撤销')
    expect(confirm).toBeTruthy()
    await confirm!.trigger('click')
    await flushPromises()

    const revokeCalls = postMock.mock.calls.filter((call) =>
      String(call[0]).includes('/revocations'),
    )
    expect(revokeCalls).toHaveLength(1)
    expect(revokeCalls[0][0]).toBe('/api/v1/distribution/platform-accounts/pa_dy_2/revocations')
    expect(revokeCalls[0][1]).toEqual({ confirm: true, reason_code: 'operator_request' })
    expect((revokeCalls[0][2] as { headers?: Record<string, string> }).headers).toEqual({
      'If-Match': '9',
    })
    wrapper.unmount()
  })

  it('第二个账号「续权 / 重新授权」打开同一 dialog 的绑定表单并预选平台', async () => {
    const { wrapper } = await mountAuth()
    await wrapper.find('[data-renew-pa="pa_dy_2"]').trigger('click')
    await flushPromises()
    const dialog = openDialog(wrapper)!
    expect(dialog.text()).toContain('提交授权')
    const select = dialog.find('select').element as HTMLSelectElement
    expect(select.value).toBe('douyin')
    wrapper.unmount()
  })
})
