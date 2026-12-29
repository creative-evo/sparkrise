/**
 * FE-04A 的契约级单测：只钉「做错会直接扣钱/建两个任务」的地方。
 *
 * 1. 没点「确认生成」前**不发**提交请求
 * 2. 提交必须带 `Idempotency-Key`（且是调用方持有的键，不是自动生成）
 * 3. 网络失败重试时**键不变**（换键 = 两个任务、两次冻结点数）
 * 4. `E0011/POLICY_MISSING` 显示「定价未配置」，不出现「免费」「系统错误」
 * 5. 受理后轮询用**服务端返回的** `status_url`，不自己拼 `/runs/{id}`
 *
 * 另外钉住纯函数：错误分类（预算 vs 未配置 vs 未知结果）与超时查单的时间窗。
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
import GenerationPage from '@/pages/generation/GenerationPage.vue'
import {
  classifyQuoteFailure,
  classifySubmitFailure,
  computeInputHash,
  findTaskInWindow,
} from '@/features/submit-generation/generationRules'
import type { ContentItemView, GenerationTaskSummary, PlanView } from '@/shared/api/types'

const openRunStreamMock = vi.fn()
vi.mock('@/app/providers/sse', () => ({
  openRunStream: (...args: unknown[]) => openRunStreamMock(...args),
}))

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

// ---------------------------------------------------------------------------
// 造数据
// ---------------------------------------------------------------------------

const PLAN: PlanView = {
  plan_id: 'plan-1',
  product_stage: 'launch',
  audience: '新客',
  scenes: [],
  selling_points: [],
  content_style: {},
  platforms: [],
  plan_period: '2026-12',
  period_start: null,
  period_end: null,
  status: 'draft',
  budget: null,
  pricing_currency: null,
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '1',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
}

const CONTENT: ContentItemView = {
  content_id: 'cnt-1',
  plan_id: 'plan-1',
  schedule_date: '2026-12-20',
  content_type: 'video',
  title: '双十一预热',
  status: 'confirmed',
  current_script_revision_id: 'scr-2',
  confirmed_script_revision_id: 'scr-2',
  requires_reconfirmation: false,
  revision: '3',
  updated_at: '2026-12-10T00:00:00Z',
}

const QUOTE = {
  quote_id: 'quo_abc123',
  action: 'video.generate',
  cost_points: 12,
  pricing_policy_id: 'policy-v7',
  input_hash: 'hash123',
  model_version_id: null,
  expires_at: '2026-12-11T10:05:00Z',
  signature: 'sig',
}

const ACCEPTED = {
  task_id: 'task-9',
  workflow_run_id: 'run-42',
  status: 'generating',
  cost_points: 12,
  points_reservation_id: 'resv_task-9',
  revision: '1',
  accepted: true,
  note: '已受理',
  owner_service: 'production',
  run_id: 'run-42',
  // 故意用**非标准**路径：证明前端用的是返回值，而不是自己拼 /runs/{id}
  status_url: '/svc/status/run-42',
  events_url: '/svc/events/run-42',
}

const SNAPSHOT = {
  owner_service: 'production',
  run_id: 'run-42',
  status: 'generating',
  run_type: 'production.generate',
  stage: 'render',
  progress: 30,
  last_event_seq: 4,
  revision: '1',
  error_code: null,
  terminal: false,
  created_at: null,
  updated_at: null,
}

function assetFixture(assetId: string, assetType: string) {
  return {
    asset_id: assetId,
    library_id: 'lib-1',
    business_node_id: 'node-1',
    category_id: null,
    asset_type: assetType,
    file_key: `assets/${assetId}.mp4`,
    sha256_hex: 'a'.repeat(64),
    size_bytes: 1024,
    duration_sec: 0,
    status: 'active',
    version: 1,
    uploader: 'acct-1',
    rights_status: 'cleared',
    tags: [] as string[],
    ai_tags: [] as string[],
    license: null,
    auth_expire: null,
    channels: [] as string[],
    commercial: true,
    angles_3d: [] as string[],
    project_tags: [] as string[],
    degraded: false,
    error_code: null,
    current_version_id: null,
    revision: '1',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

const SCRIPT_REVISION = {
  script_revision_id: 'scr-2',
  content_id: 'cnt-1',
  version_no: 2,
  title: '双十一预热 · 口播',
  script: '每天早上，都像赶一场接力。换一杯轻一点的。',
  storyboard: null,
  bgm_suggestion: null,
  cover_suggestion: null,
  input_hash: null,
  content_hash: 'b'.repeat(64),
  source_service: null,
  source_version_id: null,
  status: 'confirmed',
  confirmed_by: null,
  confirmed_at: null,
}

function primeReads(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') {
      // 列表是 `Page{items,next_cursor}`（`31` §1），`null` = 只有一页
      return { items: [PLAN], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items/cnt-1') {
      return CONTENT
    }
    if (path === '/api/v1/plan/script-revisions/scr-2') {
      return SCRIPT_REVISION
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [CONTENT], next_cursor: null }
    }
    if (path === '/api/v1/production/generation-tasks') {
      return { items: [], next_cursor: null }
    }
    if (path === ACCEPTED.status_url) {
      return SNAPSHOT
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

function taskPosts() {
  return postMock.mock.calls.filter((call) => call[0] === '/api/v1/production/generation-tasks')
}

async function mountPage(query: Record<string, string> = { content_id: 'cnt-1' }) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit']
  // 写动作要 CSRF：真实会话里它来自登录响应（只存内存）。缺了它页面会
  // 诚实地把「提交」禁用（刷新后未重新登录就是这个状态）。
  session.csrfToken = 'csrf-test-token'

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/generate', name: 'generate', component: GenerationPage },
      { path: '/preview', name: 'preview', component: { template: '<div />' } },
      { path: '/script', name: 'script', component: { template: '<div />' } },
      { path: '/settings', name: 'settings', component: { template: '<div />' } },
    ],
  })
  await router.push({ path: '/generate', query })

  const wrapper = mount(GenerationPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

/**
 * 整页重做后，「提交生成任务」= 取报价 + 打开确认框（`AC-12` 要求先报价）。
 * 页头 / 左栏 / 右栏「重新生成」都是同一个动作，取第一个即可。
 */
async function openQuote(wrapper: Awaited<ReturnType<typeof mountPage>>): Promise<void> {
  const button = wrapper.findAll('button').find((item) => item.text().includes('提交生成任务'))
  expect(button).toBeTruthy()
  await button?.trigger('click')
  await flushPromises()
}

function dialogButton(wrapper: Awaited<ReturnType<typeof mountPage>>, text: string) {
  return wrapper
    .find('[role="dialog"]')
    .findAll('button')
    .find((item) => item.text().includes(text))
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  openRunStreamMock.mockReset()
  primeReads()
  postMock.mockResolvedValue(QUOTE)
  vi.spyOn(window, 'confirm').mockImplementation(() => true)
})

// ---------------------------------------------------------------------------
// 纯函数
// ---------------------------------------------------------------------------

describe('错误分类：三种失败不能说成同一件事', () => {
  it('E0011 → policy_missing（未配置，不是免费）', () => {
    const error = new ApiError({
      kind: 'http',
      httpStatus: 503,
      code: 'E0011',
      message: '积分定价策略尚未配置',
      data: { reason: 'POLICY_MISSING' },
    })
    expect(classifyQuoteFailure(error)).toBe('policy_missing')
  })

  it('E0005 + BUDGET_EXCEEDED → budget；E0005 + REVISION_CONFLICT 不是 budget', () => {
    const budget = new ApiError({
      kind: 'http',
      httpStatus: 409,
      code: 'E0005',
      message: '积分不足：可用 3，需要 12',
      data: { reason: 'BUDGET_EXCEEDED' },
    })
    expect(classifySubmitFailure(budget)).toBe('budget')

    const conflict = new ApiError({ kind: 'http', httpStatus: 409, code: 'E0005', data: { reason: 'REVISION_CONFLICT' } })
    expect(classifySubmitFailure(conflict)).toBe('revision_conflict')
  })

  it('网络异常 → 结果未知（必须先去查单）', () => {
    const network = new ApiError({ kind: 'network', message: '网络异常' })
    expect(classifySubmitFailure(network)).toBe('unknown_outcome')
  })

  it('同键异内容 E0010 → key_mismatch（保留原记录，不自动换键）', () => {
    const mismatch = new ApiError({ kind: 'http', httpStatus: 409, code: 'E0010' })
    expect(classifySubmitFailure(mismatch)).toBe('key_mismatch')
  })
})

describe('输入指纹与超时查单', () => {
  const base = {
    contentTitle: 't',
    contentId: 'cnt-1',
    scriptRevisionId: 'scr-2',
    mode: 'script_to_video',
    ratio: '9:16',
    targetDuration: 30,
    materialPreference: 'real_first',
    assetIds: ['a1'],
    avatarId: null,
    knowledgeIds: [],
    modelVersionId: null,
  }

  it('同一输入指纹稳定，换输入就变', () => {
    expect(computeInputHash(base)).toBe(computeInputHash({ ...base }))
    expect(computeInputHash(base)).not.toBe(computeInputHash({ ...base, scriptRevisionId: 'scr-3' }))
    expect(computeInputHash(base)).not.toBe(computeInputHash({ ...base, assetIds: ['a2'] }))
  })

  it('时间窗内取最新的一条，窗口外的不算', () => {
    const now = Date.parse('2026-12-11T10:00:00Z')
    const make = (taskId: string, createdAt: string): GenerationTaskSummary => ({
      task_id: taskId,
      content_id: 'cnt-1',
      mode: 'script_to_video',
      ratio: '9:16',
      status: 'generating',
      progress: 0,
      cost_points: 12,
      artifact_id: null,
      has_output: false,
      error_code: null,
      created_at: createdAt,
      finished_at: null,
      revision: '1',
    })
    const tasks = [
      make('old', '2026-12-11T09:00:00Z'),
      make('new', '2026-12-11T09:59:30Z'),
    ]
    expect(findTaskInWindow(tasks, now)?.task_id).toBe('new')
    expect(findTaskInWindow([tasks[0] as GenerationTaskSummary], now)).toBeNull()
  })
})

// ---------------------------------------------------------------------------
// 页面
// ---------------------------------------------------------------------------

describe('报价 → 确认 → 幂等提交', () => {
  it('只报价未确认时，一个提交请求都不发', async () => {
    const wrapper = await mountPage()
    await openQuote(wrapper)

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('12')
    expect(dialog.text()).toContain('policy-v7')
    expect(taskPosts()).toHaveLength(0)
    wrapper.unmount()
  })

  it('确认后提交带 Idempotency-Key，且报价的点数/定价版本原样进 quote', async () => {
    postMock.mockImplementation(async (path: string) =>
      path === '/api/v1/account/points-quotes' ? QUOTE : ACCEPTED,
    )
    const wrapper = await mountPage()
    await openQuote(wrapper)

    const confirm = dialogButton(wrapper, '确认生成')
    expect(confirm).toBeTruthy()
    await confirm?.trigger('click')
    await flushPromises()

    const calls = taskPosts()
    expect(calls).toHaveLength(1)
    const [, body, options] = calls[0] as [string, Record<string, unknown>, { idempotencyKey?: string }]
    expect(typeof options.idempotencyKey).toBe('string')
    expect((options.idempotencyKey ?? '').length).toBeGreaterThan(10)
    expect(body.script_revision_id).toBe('scr-2')
    expect(body.quote).toEqual({
      pricing_policy_id: 'policy-v7',
      quoted_points: 12,
      quote_id: 'quo_abc123',
    })
    wrapper.unmount()
  })

  it('网络失败重试：先查单，重试用同一个幂等键', async () => {
    let attempt = 0
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/account/points-quotes') {
        return QUOTE
      }
      attempt += 1
      if (attempt === 1) {
        throw new ApiError({ kind: 'network', message: '网络异常' })
      }
      return ACCEPTED
    })

    const wrapper = await mountPage()
    await openQuote(wrapper)
    await dialogButton(wrapper, '确认生成')?.trigger('click')
    await flushPromises()
    await flushPromises()

    // 超时后先按内容查单（GET），而不是直接换键重发
    expect(
      getMock.mock.calls.some(
        (call) => call[0] === '/api/v1/production/generation-tasks' && (call[1] as { query?: { content_id?: string } })?.query?.content_id === 'cnt-1',
      ),
    ).toBe(true)
    expect(wrapper.find('[role="dialog"]').text()).toContain('提交结果未知')
    expect(taskPosts()).toHaveLength(1)

    await dialogButton(wrapper, '用同一幂等键重试')?.trigger('click')
    await flushPromises()

    const calls = taskPosts()
    expect(calls).toHaveLength(2)
    const firstKey = (calls[0] as [string, unknown, { idempotencyKey?: string }])[2].idempotencyKey
    const secondKey = (calls[1] as [string, unknown, { idempotencyKey?: string }])[2].idempotencyKey
    expect(firstKey).toBeTruthy()
    expect(secondKey).toBe(firstKey)
    wrapper.unmount()
  })

  it('E0011/POLICY_MISSING → 显示「定价未配置」，不出现「免费」「系统错误」', async () => {
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 503,
        code: 'E0011',
        message: '积分定价策略尚未配置，暂不受理该动作的报价',
        traceId: 'tr-policy-1',
        data: { reason: 'POLICY_MISSING' },
      }),
    )
    const wrapper = await mountPage()
    await openQuote(wrapper)

    const text = wrapper.text()
    expect(text).toContain('该动作暂未开放（定价未配置）')
    // 追踪编号不上屏
    expect(text).not.toContain('tr-policy-1')
    expect(text).not.toContain('免费')
    expect(text).not.toContain('系统错误')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('没有已确认条目：不出黄条、提交仍禁用，只留禁用原因 + 一行去规划页的指路', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') {
        return { items: [PLAN], next_cursor: null }
      }
      if (path === '/api/v1/plan/content-items') {
        // 只有草稿：页面的 select 必须为空，提交必须 disabled
        return {
          items: [{ ...CONTENT, status: 'draft', confirmed_script_revision_id: null }],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return { items: [], next_cursor: null }
      }
      throw new Error(`unexpected GET ${path}`)
    })

    const wrapper = await mountPage()
    // 用户反馈 6：这条黄条不该出现……
    expect(wrapper.text()).not.toContain('当前没有已确认的内容条目')
    // ……而且不许「换句措辞再画一条」：兜底分支用的是提交按钮的禁用原因，
    // 那句话同样带着「请先在规划工作台确认规划（FR-018）」，这里一并钉住
    expect(wrapper.text()).not.toContain('请先在规划工作台确认规划')
    expect(wrapper.findAll('.hint').length).toBe(0)

    const submit = wrapper.findAll('button').find((item) => item.text().includes('提交生成任务'))
    expect(submit).toBeTruthy()
    expect(submit?.attributes('disabled')).toBeDefined()
    // 禁用原因不丢：仍在按钮 title 上
    expect(submit?.attributes('title')).toContain('没有已确认的内容条目')

    // 轻量指路保留：下拉占位 + 一行可点的「去规划页确认」
    expect(wrapper.find('#gen-content').text()).toContain('暂无已确认条目')
    expect(wrapper.find('[data-testid="gen-no-confirmed-note"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="gen-go-plan"]').exists()).toBe(true)
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  /**
   * 脚本驱动入口（规划页「生成视频和文案」→ `/generate?from=script&prompt=…`）
   * 是**零确认条目**下最常被用户走到的路径，也是最容易「黄条又冒出来」的路径：
   * 兜底分支的文案此时同样是非空的 `submitBlockReason`。所以单独钉一次。
   */
  it('脚本驱动进入且零确认条目：同样不出黄条，指路小字仍在', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') {
        return { items: [PLAN], next_cursor: null }
      }
      if (path === '/api/v1/plan/content-items') {
        return {
          items: [{ ...CONTENT, status: 'draft', confirmed_script_revision_id: null }],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return { items: [], next_cursor: null }
      }
      throw new Error(`unexpected GET ${path}`)
    })

    const wrapper = await mountPage({ from: 'script', prompt: '夏日新品冷萃咖啡上市，晨间通勤场景' })

    expect(wrapper.text()).not.toContain('当前没有已确认的内容条目')
    expect(wrapper.text()).not.toContain('请先在规划工作台确认规划')
    expect(wrapper.findAll('.hint').length).toBe(0)

    const submit = wrapper.findAll('button').find((item) => item.text().includes('提交生成任务'))
    expect(submit?.attributes('disabled')).toBeDefined()
    expect(submit?.attributes('title')).toContain('没有已确认的内容条目')
    expect(wrapper.find('[data-testid="gen-no-confirmed-note"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('余额不足（409 + E0005/BUDGET_EXCEEDED）：确认框如实说点数不足，不出现假成功', async () => {
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/account/points-quotes') {
        return QUOTE
      }
      throw new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '积分不足：可用 3，需要 12',
        data: { reason: 'BUDGET_EXCEEDED' },
      })
    })

    const wrapper = await mountPage()
    await openQuote(wrapper)
    await dialogButton(wrapper, '确认生成')?.trigger('click')
    await flushPromises()
    await flushPromises()

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('点数不足')
    expect(dialog.text()).toContain('积分不足：可用 3，需要 12')
    // 状态 chip 只能停在「等待生成」：失败就是失败，不能显示成片子好了
    expect(wrapper.findAll('.panel-head .chip').map((chip) => chip.text())).toContain('等待生成')
    expect(wrapper.text()).not.toContain('AI 生成 · 已标识')
    expect(wrapper.text()).not.toContain('AI 标识已注入')
    wrapper.unmount()
  })

  it('mix 模式才出现素材提示条；四个画幅都在，且素材只取图片/视频', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') {
        return { items: [PLAN], next_cursor: null }
      }
      if (path === '/api/v1/plan/content-items') {
        return { items: [CONTENT], next_cursor: null }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return { items: [], next_cursor: null }
      }
      if (path === '/api/v1/asset/assets') {
        return {
          items: [
            {
              ...assetFixture('a1', 'image'),
              file_key: 'assets/t/2026/12/产品主图.png',
            },
            { ...assetFixture('a2', 'audio'), file_key: 'assets/t/2026/12/背景音.mp3' },
            { ...assetFixture('a3', 'video'), file_key: 'assets/t/2026/12/街头实拍.mp4' },
          ],
          next_cursor: null,
        }
      }
      throw new Error(`unexpected GET ${path}`)
    })

    const wrapper = await mountPage()
    const session = useSessionStore()
    session.capabilities = ['plan_manage', 'content_edit', 'asset_manage']

    // 进入页面默认是纯 AI：没有素材提示条
    expect(wrapper.findAll('.src-list').length).toBe(0)
    expect(wrapper.findAll('.chips .chip-btn').map((chip) => chip.text())).toEqual(['9:16', '3:4', '16:9', '1:1'])

    await wrapper.findAll('.mini-seg button').find((b) => b.text().includes('AI + 实拍混剪'))?.trigger('click')
    await flushPromises()
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).toContain('已自动匹配品牌素材库片段，混剪成片可追溯来源')
    const srcs = wrapper.findAll('.src-list .src').map((btn) => btn.text())
    expect(srcs).toEqual(['产品主图.png', '街头实拍.mp4'])
    wrapper.unmount()
  })

  it('任务队列：模式/状态都中文化，英文枚举不落到界面上', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') {
        return { items: [PLAN], next_cursor: null }
      }
      if (path === '/api/v1/plan/content-items') {
        return { items: [CONTENT], next_cursor: null }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return {
          items: [
            {
              task_id: 'ptk_test_0001',
              content_id: 'cnt-1',
              mode: 'mixed',
              ratio: '9:16',
              status: 'failed',
              progress: 0,
              cost_points: 140,
              artifact_id: null,
              has_output: false,
              error_code: 'E3001',
              created_at: '2026-12-13T01:20:00',
              finished_at: '2026-12-13T01:21:00',
              revision: '1',
            },
          ],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/production/generation-tasks/ptk_test_0001') {
        return {
          task_id: 'ptk_test_0001',
          workflow_run_id: 'run-1',
          content_id: 'cnt-1',
          mode: 'mixed',
          ratio: '9:16',
          voice: null,
          bgm: null,
          target_duration: 30,
          material_preference: 'real_first',
          avatar_id: null,
          knowledge_ids: [],
          status: 'failed',
          stage: 'model',
          progress: 0,
          error_code: 'E3001',
          audit_status: 'pending',
          billing_state: 'released',
          cost_points: 140,
          artifact_id: null,
          script_revision_ref: 'scr-2',
          input_hash: null,
          model_version_id: null,
          script_snapshot: {},
          source_snapshot: {},
          revision: '1',
          created_at: '2026-12-13T01:20:00',
          finished_at: '2026-12-13T01:21:00',
        }
      }
      throw new Error(`unexpected GET ${path}`)
    })

    const wrapper = await mountPage()
    const text = wrapper.text()
    expect(text).toContain('AI + 实拍混剪')
    expect(text).toContain('生成失败')
    expect(text).toContain('140 点')
    expect(text).not.toContain('mixed')
    expect(text).not.toContain('failed')
    // 错误码要露出来（支持排查）：E3001 必须可见
    expect(text).toContain('E3001')
    expect(wrapper.findAll('.panel-head .chip').map((chip) => chip.text())).toContain('生成失败')
    wrapper.unmount()
  })

  it('受理后用服务端返回的 status_url 轮询（不自己拼 /runs/{id}）', async () => {
    postMock.mockImplementation(async (path: string) =>
      path === '/api/v1/account/points-quotes' ? QUOTE : ACCEPTED,
    )
    let sseOpts: any = null
    openRunStreamMock.mockImplementation((_url: string, opts: any) => {
      sseOpts = opts
      return { close: vi.fn(), lastSeq: 0 }
    })
    const wrapper = await mountPage()
    await openQuote(wrapper)
    await dialogButton(wrapper, '确认生成')?.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    // SSE 断线 → 回退 status_url 轮询（地址来自 202 响应，不自己拼 /runs/{id}）
    sseOpts.onFatal(new Error('sse down'))
    await flushPromises()
    await flushPromises()

    expect(getMock.mock.calls.some((call) => call[0] === ACCEPTED.status_url)).toBe(true)
    // 进度只能来自服务端快照：30% 与 status_url 都要如实出现在页面上
    expect(wrapper.text()).toContain('进度来自服务端')
    expect(wrapper.text()).toContain('30%')
    expect(wrapper.text()).toContain('/svc/status/run-42')
    wrapper.unmount()
  })
})

/**
 * 配套文案区（原型 `renderCopySection`，`SparkRise(2).html:1471-1474`）。
 *
 * 原型这里是演示数组 `state.scriptCopy`；本页取**选定条目的已确认脚本修订**
 * （`PL-07` 只读），没有修订就如实说没有，不摆写死的多平台标题。
 */
describe('配套文案：取自已确认脚本修订', () => {
  it('渲染标题 + 口播文案，并标出脚本版本', async () => {
    const wrapper = await mountPage()

    const section = wrapper.find('[data-testid="gen-copy-section"]')
    expect(section.exists()).toBe(true)
    expect(section.text()).toContain('配套文案')
    // 副题对齐原型 `renderCopySection`（`SparkRise(2).html:1473`）
    expect(section.text()).toContain('与成片匹配的多平台标题 / 简介')
    expect(section.text()).toContain('双十一预热 · 口播')
    expect(section.text()).toContain('每天早上，都像赶一场接力')
    expect(section.text()).toContain('脚本版本 v2')
    wrapper.unmount()
  })

  it('没有已确认脚本修订时不编文案，说清下一步', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/plan/plans') {
        return { items: [PLAN], next_cursor: null }
      }
      if (path === '/api/v1/plan/content-items/cnt-1') {
        return { ...CONTENT, current_script_revision_id: null, confirmed_script_revision_id: null }
      }
      if (path === '/api/v1/plan/content-items') {
        return {
          items: [{ ...CONTENT, current_script_revision_id: null, confirmed_script_revision_id: null }],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/production/generation-tasks') {
        return { items: [], next_cursor: null }
      }
      throw new Error(`unexpected GET ${path}`)
    })
    const wrapper = await mountPage()

    const section = wrapper.find('[data-testid="gen-copy-section"]')
    expect(section.text()).toContain('还没有已确认的脚本修订')
    wrapper.unmount()
  })
})

/**
 * 「进入剪辑台」必须带 task_id。此前没任务时也会跳过去，用户落到 /edit 只看到
 * 「缺少 task_id」的报错框（= 用户截图里的「剪辑功能缺失」）。
 */
describe('进入剪辑台：没有任务就禁用，不把人白跳一次', () => {
  it('还没提交过生成 → 按钮禁用并写明原因', async () => {
    const wrapper = await mountPage()

    const button = wrapper.find('[data-testid="gen-go-edit"]')
    expect(button.exists()).toBe(true)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('title')).toContain('还没有生成任务')
    wrapper.unmount()
  })
})
