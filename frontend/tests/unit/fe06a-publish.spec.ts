/**
 * P-014 `/publish` 契约级单测（63 P-W1 多账号版；原 FE-06A 守卫保持）。
 *
 * 原型 `SparkRise(2).html: renderPublish` 是演示脚本，这里测的是**真实契约**：
 *
 * 1. 一次确认 → **一次 DS-03**（targets 1..20，整批一个幂等键；响应 `RunAcceptedSet`
 *    按 `target_key` 关联回账号行；不再逐账号循环 POST）
 * 2. `unknown` 只说「结果待核实，暂勿重复发布」+ 查单，**不出现**已发布/失败，
 *    也**不给重试**、不引导转导出（63 §C1.4）
 * 3. 只有 `failed`/`rejected` 才给「重试此目标」，且一次只重试**这一条**子任务
 *    （31 形状单 target）；仍要求勾选确认
 * 4. 未授权/过期/已撤销账号不可勾选并引导授权（`/auth?platform=...`）
 * 5. 外发前必须弹 `PublishReviewDialog` 并勾选「明白外发后无法撤回」
 * 6. 页面文本里不出现英文原始枚举（queued/unknown/failed/...）
 * 7. `/publish?auth=1` 打开的是与 `/auth` 共用的同一个 AuthorizationDialog
 * 8. `confirmed` 不再称「已发布」，显示「平台已接收，公开状态未核验」
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import type {
  ArtifactView,
  BusinessNodeView,
  ContentItemView,
  Page,
  PlanView,
  PlatformAccountView,
  PublishTaskListResponse,
  PublishTaskView,
  RunSnapshot,
} from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import { AuthorizationDialog } from '@/features/connect-platform'
import PublishingPage from '@/pages/publishing/PublishingPage.vue'
import AuthorizationHostPage from '@/pages/publishing/AuthorizationHostPage.vue'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

// jsdom 没有实现 <dialog> 的 showModal/close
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

const DOUYIN = {
  pa_id: 'pa_douyin',
  platform: 'douyin',
  external_account_id: 'dy_001',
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
  revision: '2',
  created_at: '2026-12-01T00:00:00Z',
} as PlatformAccountView

const XHS = {
  ...DOUYIN,
  pa_id: 'pa_xhs',
  platform: 'xiaohongshu',
  external_account_id: 'xhs_001',
  // 已撤销授权：卡片必须被拦截，不能选
  auth_status: 'revoked',
  auth_expire: null,
  revision: '1',
} as PlatformAccountView

const makeTask = (overrides: Partial<PublishTaskView> = {}): PublishTaskView => ({
  publish_id: 'pub_1',
  platform: 'douyin',
  platform_account_id: 'pa_douyin',
  content_id: 'cnt_1',
  batch_id: 'pb_1',
  title: '跑测发布',
  publish_command_id: 'pb_1:0:douyin',
  status: 'queued',
  outcome_state: 'unknown',
  artifact_id: 'art_1',
  artifact_revision: '7',
  revision: '1',
  published_url: null,
  error_code: null,
  workflow_run_id: 'run_1',
  created_at: '2026-12-12T14:48:51.721206',
  ...overrides,
})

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
  created_at: '2026-12-12T14:48:51.602209Z',
  updated_at: '2026-12-12T14:50:05.299110Z',
}

function prime(
  options: {
    tasks?: PublishTaskView[]
    accounts?: PlatformAccountView[]
    artifacts?: ArtifactView[]
    content?: ContentItemView
    contents?: ContentItemView[]
    run?: RunSnapshot | null
  } = {},
): void {
  const list: PublishTaskListResponse = {
    items: options.tasks ?? [],
    summary: {
      total: (options.tasks ?? []).length,
      by_status: {},
      by_outcome: {},
      partial_success: false,
      resend_allowed: true,
    },
    next_cursor: null,
  }
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') {
      return { items: [PLAN], next_cursor: null } satisfies Page<PlanView>
    }
    if (path === '/api/v1/plan/content-items') {
      return {
        items: options.contents ?? [options.content ?? CONTENT],
        next_cursor: null,
      } satisfies Page<ContentItemView>
    }
    if (path === '/api/v1/asset/business-nodes') {
      return {
        items: [ROOT_NODE],
        next_cursor: null,
      } satisfies Page<BusinessNodeView>
    }
    if (path === '/api/v1/asset/artifacts') {
      return { items: options.artifacts ?? [ARTIFACT], next_cursor: null } satisfies Page<ArtifactView>
    }
    if (path === '/api/v1/distribution/platform-accounts') {
      return { items: options.accounts ?? [DOUYIN, XHS] }
    }
    if (path === '/api/v1/distribution/publish-tasks') {
      return list
    }
    if (path.startsWith('/api/v1/distribution/runs/')) {
      return options.run === undefined ? RUN : options.run
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountPage(
  options: Parameters<typeof prime>[0] & { capabilities?: string[]; query?: Record<string, string> } = {},
) {
  prime(options)
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = options.capabilities ?? [
    'publish',
    'plan_manage',
    'data_view_export',
    'account_manage',
    'asset_manage',
  ]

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
  return { wrapper, router }
}

const buttonsByText = (wrapper: VueWrapper, text: string) =>
  wrapper.findAll('button').filter((btn) => btn.text() === text)

/** 账号行按 `pa_id` 取（同平台多账号各自一行）。 */
const accountRow = (wrapper: VueWrapper, paId: string) =>
  wrapper.find(`[data-testid="account-row"][data-pa-id="${paId}"]`)

/** 勾选某个账号（按 pa_id，而不是按平台首个）。 */
async function checkAccount(wrapper: VueWrapper, paId: string): Promise<void> {
  await accountRow(wrapper, paId).find('input[type="checkbox"]').setValue(true)
  await flushPromises()
}

/** 当前打开的对话框（Dialog 始终渲染 `<dialog>`，以 open 属性区分）。 */
const openDialog = (wrapper: VueWrapper) =>
  wrapper.findAll('dialog').find((d) => d.attributes('open') !== undefined)

/** 右栏主提交按钮（核对并发布 / 生成素材包）。 */
const submitButton = (wrapper: VueWrapper) =>
  wrapper.find('[data-testid="publish-submit"] button')

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('一次确认 → 一次 DS-03（每目标独立 run，按 target_key 关联）', () => {
  const DOUYIN2 = { ...DOUYIN, pa_id: 'pa_douyin_2', external_account_id: 'dy_002' } as PlatformAccountView

  it('选两个自动账号提交 → 只发 1 次 DS-03，targets 2 项、含 batch_input_hash/confirmed、target_key 稳定', async () => {
    postMock.mockImplementation(
      async (_path: string, body: { targets: { target_key: string; platform_account_id: string }[] }) => ({
        batch_id: 'pb_1',
        tasks: body.targets.map((target) => ({
          target_key: target.target_key,
          platform_account_id: target.platform_account_id,
          artifact_ref: 'art_1:7',
          run: {
            owner_service: 'distribution',
            run_id: `run_${target.target_key}`,
            command_id: `cmd:${target.target_key}`,
            status_url: `/runs/run_${target.target_key}`,
            events_url: `/runs/run_${target.target_key}/events`,
            status: 'queued',
            revision: '1',
          },
        })),
      }),
    )

    const { wrapper } = await mountPage({ accounts: [DOUYIN, DOUYIN2] })

    await checkAccount(wrapper, 'pa_douyin')
    await checkAccount(wrapper, 'pa_douyin_2')

    await submitButton(wrapper).trigger('click')
    await flushPromises()

    // 最终确认弹窗按账号列出，未勾选「无法撤回」时确认按钮禁用，点了也不会发请求
    const dialog = openDialog(wrapper)
    expect(dialog).toBeTruthy()
    expect(dialog!.findAll('[data-testid="review-target"]')).toHaveLength(2)
    const confirms = dialog!.findAll('button').filter((btn) => btn.text() === '确认提交 2 项')
    expect(confirms).toHaveLength(1)
    expect(confirms[0].attributes('disabled')).toBeDefined()
    await confirms[0].trigger('click')
    await flushPromises()
    expect(postMock.mock.calls).toHaveLength(0)

    await dialog!.find('input[data-testid="review-ack"]').setValue(true)
    await flushPromises()
    await confirms[0].trigger('click')
    await flushPromises()
    await flushPromises()

    const submits = postMock.mock.calls.filter(
      (call) => call[0] === '/api/v1/distribution/publish-tasks',
    )
    // 关键：两个自动目标 → 仅 1 次 DS-03 请求，body.targets 含 2 项
    expect(submits).toHaveLength(1)
    const body = submits[0][1] as {
      targets: { target_key: string; platform_account_id: string; artifact_ref: string }[]
      confirmed: boolean
      batch_input_hash: string
      command_id: string
      batch_id: string
    }
    expect(body.targets).toHaveLength(2)
    expect(body.confirmed).toBe(true)
    expect(body.batch_input_hash).toMatch(/^[0-9a-f]{64}$/)
    expect(body.targets.map((target) => target.target_key)).toEqual(['pa_douyin', 'pa_douyin_2'])
    expect(body.targets.every((target) => target.artifact_ref === 'art_1:7')).toBe(true)
    // 整批一个幂等键
    const idemKey = submits[0][2] as { idempotencyKey?: string }
    expect(idemKey.idempotencyKey).toBe(body.command_id)

    // 202 RunAcceptedSet 按 target_key 关联回各账号行（显示逐目标 run 句柄）
    expect(wrapper.text()).toContain('run run_pa_douyin')
    expect(wrapper.text()).toContain('run run_pa_douyin_2')

    wrapper.unmount()
  })

  it('没有可用成品 → 提交按钮禁用并写清缺什么，一个请求都不发', async () => {
    const { wrapper } = await mountPage({ artifacts: [] })

    await checkAccount(wrapper, 'pa_douyin')

    const submit = submitButton(wrapper)
    expect(submit.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('可外发的成品')
    await submit.trigger('click')
    await flushPromises()
    expect(postMock.mock.calls).toHaveLength(0)

    wrapper.unmount()
  })

  it('脚本未确认 → 提交按钮禁用，提示先去剪辑台确认', async () => {
    const { wrapper } = await mountPage({
      content: { ...CONTENT, requires_reconfirmation: true },
    })
    await checkAccount(wrapper, 'pa_douyin')

    const submit = submitButton(wrapper)
    expect(submit.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('脚本还没确认')

    wrapper.unmount()
  })
})

describe('unknown：只说「结果待核实」，查单不重发、不引导手工补发', () => {
  it('unknown 行出现结果待核实 + 查单，不出现「已确认发布」「发布失败」「转导出」，也没有重试', async () => {
    const { wrapper } = await mountPage({
      tasks: [makeTask({ status: 'failed', outcome_state: 'unknown' })],
      // run 还没终结：这时候只能说「结果待核实」，不能下结论
      run: { ...RUN, status: 'running', terminal: false },
    })

    const text = wrapper.text()
    expect(text).toContain('结果待核实，暂勿重复发布')
    expect(text).toContain('可能已发出，也可能没发出')
    expect(text).not.toContain('已确认发布')
    // 不能说成「平台明确返回失败」
    expect(text).not.toContain('平台明确返回失败')

    expect(buttonsByText(wrapper, '查单')).toHaveLength(1)
    // 63 §C1.4：unknown 禁止重发，也不引导转导出/手工补发
    expect(buttonsByText(wrapper, '转导出')).toHaveLength(0)
    // unknown 绝不能给「重试」：那等于重复外发
    expect(buttonsByText(wrapper, '重试此目标')).toHaveLength(0)

    wrapper.unmount()
  })

  it('查单只登记对账请求（命令号自动带出），不发新的发布任务', async () => {
    postMock.mockResolvedValue({
      publish_id: 'pub_1',
      status: 'reconciling',
      accepted: true,
      note: '将查询平台结果，不会重新发布',
    })
    const { wrapper } = await mountPage({
      tasks: [makeTask({ status: 'failed', outcome_state: 'unknown' })],
    })

    await buttonsByText(wrapper, '查单')[0].trigger('click')
    await flushPromises()

    // 历史行的原命令号来自 DS-04 的 publish_command_id，不需要用户瞎填
    const commandInput = wrapper.find('dialog input[type="text"]')
    expect((commandInput.element as HTMLInputElement).value).toBe('pb_1:0:douyin')

    await buttonsByText(wrapper, '提交查单')[0].trigger('click')
    await flushPromises()

    const calls = postMock.mock.calls.filter((call) =>
      String(call[0]).includes('/reconciliation-requests'),
    )
    expect(calls).toHaveLength(1)
    expect(calls[0][1]).toMatchObject({
      original_command_id: 'pb_1:0:douyin',
      reason_code: 'receipt_lost',
    })
    expect(
      postMock.mock.calls.filter((call) => call[0] === '/api/v1/distribution/publish-tasks'),
    ).toHaveLength(0)

    wrapper.unmount()
  })
})

describe('失败行：只重试这一条目标（不整批重发）', () => {
  it('failed 行给「重试此目标」+「转导出」，且没有「全部重试」；confirmed 不称已发布', async () => {
    const { wrapper } = await mountPage({
      tasks: [
        makeTask({ publish_id: 'pub_a', outcome_state: 'confirmed', status: 'published' }),
        makeTask({ publish_id: 'pub_b', outcome_state: 'failed', status: 'failed' }),
      ],
    })

    expect(buttonsByText(wrapper, '重试此目标')).toHaveLength(1)
    expect(wrapper.text()).not.toContain('全部重试')
    // 平台已接收 ≠ 已发布（D3）：不得出现旧文案「已确认发布」
    expect(wrapper.text()).toContain('平台已接收，公开状态未核验')
    expect(wrapper.text()).not.toContain('已确认发布')
    // 已接收的行没有重试入口
    expect(buttonsByText(wrapper, '重试此目标')).toHaveLength(1)
    expect(buttonsByText(wrapper, '转导出')).toHaveLength(1)

    wrapper.unmount()
  })

  it('重试只提交这一条：一个 target（31 形状），新命令号，且仍要求勾选确认', async () => {
    postMock.mockResolvedValue({
      batch_id: 'pb_retry',
      tasks: [
        {
          target_key: 'pa_douyin',
          platform_account_id: 'pa_douyin',
          artifact_ref: 'art_1:7',
          run: {
            owner_service: 'distribution',
            run_id: 'run_retry',
            command_id: 'cmd:retry',
            status_url: '/runs/run_retry',
            events_url: '/runs/run_retry/events',
            status: 'queued',
            revision: '1',
          },
        },
      ],
    })
    const { wrapper } = await mountPage({
      tasks: [makeTask({ publish_id: 'pub_b', outcome_state: 'failed', status: 'failed' })],
    })

    await buttonsByText(wrapper, '重试此目标')[0].trigger('click')
    await flushPromises()
    expect(postMock.mock.calls).toHaveLength(0)

    const dialog = openDialog(wrapper)
    expect(dialog).toBeTruthy()
    await dialog!.find('input[data-testid="retry-ack"]').setValue(true)
    await flushPromises()
    await buttonsByText(wrapper, '确认重试此目标')[0].trigger('click')
    await flushPromises()

    const submits = postMock.mock.calls.filter(
      (call) => call[0] === '/api/v1/distribution/publish-tasks',
    )
    expect(submits).toHaveLength(1)
    const body = submits[0][1] as {
      content_id: string
      confirmed: boolean
      batch_input_hash: string
      targets: {
        target_key: string
        platform_account_id: string
        artifact_ref: string
        approval_input_hash: string
      }[]
    }
    expect(body.confirmed).toBe(true)
    expect(body.content_id).toBe('cnt_1')
    expect(body.targets).toHaveLength(1)
    expect(body.targets[0].artifact_ref).toBe('art_1:7')
    expect(body.targets[0].target_key).toBe('pa_douyin')
    expect(body.targets[0].platform_account_id).toBe('pa_douyin')
    expect(body.targets[0].approval_input_hash).toBeTruthy()
    expect(body.batch_input_hash).toMatch(/^[0-9a-f]{64}$/)

    wrapper.unmount()
  })
})

describe('部分成功：如实显示，不折叠成单一结果', () => {
  it('2 成功 1 失败 → 「2 成功 / 1 失败」+ 部分成功', async () => {
    const { wrapper } = await mountPage({
      tasks: [
        makeTask({ publish_id: 'pub_a', outcome_state: 'confirmed', status: 'published' }),
        makeTask({ publish_id: 'pub_b', outcome_state: 'confirmed', status: 'published' }),
        makeTask({ publish_id: 'pub_c', platform: 'kuaishou', outcome_state: 'failed', status: 'failed' }),
      ],
    })

    const text = wrapper.text()
    expect(text).toContain('2 平台已接收 / 1 失败')
    expect(text).toContain('部分成功')

    wrapper.unmount()
  })
})

describe('授权：未授权/过期/已撤销账号不可勾选并引导授权', () => {
  it('已撤销授权账号的勾选框禁用 + 去授权链接；未授权平台仍列出目录', async () => {
    const { wrapper } = await mountPage()

    // 平台分组全部列出（7 个），只有有账号的组才带账号行
    expect(wrapper.findAll('.plat-group')).toHaveLength(7)
    const xhsRow = accountRow(wrapper, 'pa_xhs')
    expect(xhsRow.text()).toContain('已撤销授权')
    expect(xhsRow.find('input[type="checkbox"]').attributes('disabled')).toBeDefined()
    // 去授权入口精确带平台参数（/auth?platform=xiaohongshu）
    const authLink = xhsRow.find('a')
    expect(authLink.attributes('href')).toContain('/auth')
    expect(authLink.attributes('href')).toContain('platform=xiaohongshu')

    // 没有账号的平台显示「未授权」+ 去授权引导
    const wechatGroup = wrapper
      .findAll('.plat-group')
      .filter((el) => el.attributes('data-platform') === 'shipinhao')[0]
    expect(wechatGroup.text()).toContain('未授权')
    expect(wechatGroup.text()).toContain('去授权')

    // 未选中的账号不会出现在文案适配里
    expect(wrapper.find('.import-tabs').exists()).toBe(false)

    wrapper.unmount()
  })

  it('没有 publish 能力 → 权限态，不渲染平台卡片', async () => {
    const { wrapper } = await mountPage({ capabilities: ['data_view_export'] })
    expect(wrapper.text()).toContain('没有发布权限')
    expect(wrapper.findAll('.plat')).toHaveLength(0)
    wrapper.unmount()
  })
})

describe('文案与排期：按账号分开（pa_id 定位，不串写）', () => {
  it('切账号后标题互不覆盖，定时开关出现时间输入', async () => {
    const { wrapper } = await mountPage({
      accounts: [DOUYIN, { ...XHS, auth_status: 'authorized', auth_expire: '2027-01-01T00:00:00Z' }],
    })
    await checkAccount(wrapper, 'pa_douyin')

    const titleInput = () => wrapper.findAll('input[placeholder*="的标题"]')[0]
    await titleInput().setValue('抖音标题')
    await flushPromises()

    await checkAccount(wrapper, 'pa_xhs')
    const chips = wrapper.findAll('.import-tabs .chip-btn')
    expect(chips).toHaveLength(2)

    // 切到小红书：输入框是它自己的空值，不是抖音的值
    expect((titleInput().element as HTMLInputElement).value).toBe('')
    await titleInput().setValue('小红书标题')
    await flushPromises()

    await wrapper.find('[data-testid="target-tabs"] .chip-btn[data-pa-id="pa_douyin"]').trigger('click')
    await flushPromises()
    expect((titleInput().element as HTMLInputElement).value).toBe('抖音标题')

    // 立即发布时不出现时间输入；切到定时才出现
    expect(wrapper.find('input[type="datetime-local"]').exists()).toBe(false)
    await wrapper.findAll('.radio-line input[type="radio"]')[1].setValue(true)
    await flushPromises()
    expect(wrapper.find('input[type="datetime-local"]').exists()).toBe(true)

    wrapper.unmount()
  })
})

describe('文案与状态：不暴露英文原始枚举', () => {
  it('页面文本里没有 queued / unknown / failed / pending / draft 等后端状态串', async () => {
    const { wrapper } = await mountPage({
      tasks: [
        makeTask({ publish_id: 'pub_a', status: 'queued', outcome_state: 'unknown' }),
        makeTask({ publish_id: 'pub_b', status: 'failed', outcome_state: 'failed' }),
      ],
    })

    const text = wrapper.text()
    for (const raw of ['queued', 'publishing', 'unknown', 'failed', 'pending', 'draft', 'succeeded']) {
      expect(text.toLowerCase()).not.toContain(raw)
    }
    // 真实错误码可以出现（它是机器码，不是状态枚举）
    expect(text).toContain('PortNotConfiguredError')

    wrapper.unmount()
  })
})

describe('授权 dialog 共用：/auth 与 /publish?auth=1 是同一个组件', () => {
  it('/publish?auth=1 深链直接打开 AuthorizationDialog', async () => {
    const { wrapper } = await mountPage({ query: { auth: '1' } })
    const dialog = wrapper.findComponent(AuthorizationDialog)
    expect(dialog.exists()).toBe(true)
    expect(dialog.props('open')).toBe(true)
    wrapper.unmount()
  })
})

describe('成品解析权限：没有 asset_manage 就禁用外发并说明原因', () => {
  it('缺 asset_manage → 提交按钮禁用，原因写明 AS-25/AS-32 要求该能力', async () => {
    const { wrapper } = await mountPage({
      capabilities: ['publish', 'plan_manage', 'data_view_export'],
    })
    await checkAccount(wrapper, 'pa_douyin')

    const submit = submitButton(wrapper)
    expect(submit.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('asset_manage')
    await submit.trigger('click')
    await flushPromises()
    expect(postMock.mock.calls).toHaveLength(0)

    wrapper.unmount()
  })
})

describe('run 已终止但任务还停在排队：不许写「排队中」', () => {
  it('run=dead + 任务 queued/unknown → 只说「外发未完成」，动作只有查单', async () => {
    const { wrapper } = await mountPage({
      tasks: [makeTask({ status: 'queued', outcome_state: 'unknown' })],
      // 默认 RUN 就是 dead + PortNotConfiguredError
    })

    const text = wrapper.text()
    expect(text).toContain('外发未完成（执行器已终止）')
    // 不能同时写「排队中」：那会和「执行器已终止」自相矛盾
    expect(text).not.toContain('排队中')
    expect(buttonsByText(wrapper, '查单')).toHaveLength(1)
    expect(buttonsByText(wrapper, '重试')).toHaveLength(0)
    expect(text).toContain('PortNotConfiguredError')

    wrapper.unmount()
  })
})

describe('getRootNodeId：命中即停（注释与实现一致）', () => {
  it('第一页就有根 → 只发 1 个请求，即使 next_cursor 非空', async () => {
    getMock.mockResolvedValue({
      items: [ROOT_NODE, { ...ROOT_NODE, node_id: 'nod_child', parent_node_id: 'nod_1' }],
      // 还有下一页也不该再翻：函数只要一个根
      next_cursor: 'page-2',
    })

    const { getRootNodeId } = await import('@/features/publish')
    const nodeId = await getRootNodeId('lib-1')

    expect(nodeId).toBe('nod_1')
    expect(getMock).toHaveBeenCalledTimes(1)
  })

  it('根在第二页 → 翻一次就返回，不拉全量', async () => {
    getMock
      .mockResolvedValueOnce({
        items: [{ ...ROOT_NODE, node_id: 'nod_child', parent_node_id: 'nod_1' }],
        next_cursor: 'c2',
      })
      .mockResolvedValueOnce({ items: [ROOT_NODE], next_cursor: 'c3' })

    const { getRootNodeId } = await import('@/features/publish')
    const nodeId = await getRootNodeId('lib-1')

    expect(nodeId).toBe('nod_1')
    // 第二页命中就停：第三页（c3）不请求
    expect(getMock).toHaveBeenCalledTimes(2)
  })

  it('翻到末尾都没有根 → 返回 null（页面据此禁用外发，不猜节点）', async () => {
    getMock.mockResolvedValue({
      items: [{ ...ROOT_NODE, node_id: 'nod_child', parent_node_id: 'nod_1' }],
      next_cursor: null,
    })

    const { getRootNodeId } = await import('@/features/publish')
    expect(await getRootNodeId('lib-1')).toBeNull()
  })
})

describe('深链 ?content_id=：精确联动，不静默换内容', () => {
  // 默认排序是「已确认优先 → schedule_date 倒序」，所以不带 query 时选的是 CNT_NEW
  const CNT_NEW = { ...CONTENT, content_id: 'cnt_new', schedule_date: '2026-12-20' } as ContentItemView
  const CNT_OLD = { ...CONTENT, content_id: 'cnt_old', schedule_date: '2026-12-02' } as ContentItemView

  it('带 content_id 且存在 → 选中的就是它（不是默认第一条）', async () => {
    const { wrapper } = await mountPage({
      contents: [CNT_NEW, CNT_OLD],
      artifacts: [ARTIFACT, { ...ARTIFACT, artifact_id: 'art_old', content_id: 'cnt_old' }],
      query: { content_id: 'cnt_old' },
    })

    const select = wrapper.find('select').element as HTMLSelectElement
    expect(select.value).toBe('cnt_old')
    expect(wrapper.find('.detail-head').text()).toContain('#cnt_old')
    // 精确命中时不应该出现「不在列表里」的提示
    expect(wrapper.text()).not.toContain('指向的内容不在本库可发布列表中')

    wrapper.unmount()
  })

  it('带 content_id 但不在列表 → 有可见提示，且明确告知是按列表改选（不装作选中了它）', async () => {
    const { wrapper } = await mountPage({
      contents: [CNT_NEW, CNT_OLD],
      query: { content_id: 'cnt_ghost' },
    })

    const text = wrapper.text()
    expect(text).toContain('?content_id=cnt_ghost 指向的内容不在本库可发布列表中')
    // 提示必须是可见文本（alert 语义），不是只写进 title
    const alert = wrapper.findAll('[role="alert"]').filter((el) => el.text().includes('cnt_ghost'))
    expect(alert.length).toBeGreaterThan(0)
    // 不能把选中值设成不存在的那条
    const select = wrapper.find('select').element as HTMLSelectElement
    expect(select.value).not.toBe('cnt_ghost')
    expect(select.value).toBe('cnt_new')

    wrapper.unmount()
  })

  it('带 content_id 且选中了，但该内容没有成品 → 明确说「该内容还没有成片产物」，外发禁用', async () => {
    const { wrapper } = await mountPage({
      contents: [CNT_NEW, CNT_OLD],
      // 只给 cnt_new 产物，cnt_old 没有
      artifacts: [ARTIFACT],
      query: { content_id: 'cnt_old' },
    })
    await checkAccount(wrapper, 'pa_douyin')

    const text = wrapper.text()
    expect(text).toContain('已按 ?content_id=cnt_old 选中')
    expect(text).toContain('该内容还没有成片产物')
    // 仍然选中这一条，没有落回 cnt_new
    const select = wrapper.find('select').element as HTMLSelectElement
    expect(select.value).toBe('cnt_old')
    expect(submitButton(wrapper).attributes('disabled')).toBeDefined()

    wrapper.unmount()
  })

  it('不带 content_id → 维持原默认行为（第一条已确认的）', async () => {
    const { wrapper } = await mountPage({ contents: [CNT_NEW, CNT_OLD] })

    const select = wrapper.find('select').element as HTMLSelectElement
    expect(select.value).toBe('cnt_new')
    expect(wrapper.text()).not.toContain('?content_id=')
    // 页面上可能还有别的 alert 型提示（States 用的是 role=alert），只断言没有深链提示
    expect(
      wrapper.findAll('[role="alert"]').filter((el) => el.text().includes('content_id')).length,
    ).toBe(0)

    wrapper.unmount()
  })
})

// ---------------------------------------------------------------------------
// 问题 7：`/publish` 的「去授权」落到原型样式的「授权管理」页
// ---------------------------------------------------------------------------

describe('授权管理页（/auth）', () => {
  async function mountAuth(query: Record<string, string> = {}) {
    prime({})
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.status = 'authenticated'
    session.tenantId = 'tenant-1'
    session.libraryId = 'lib-1'
    session.capabilities = ['publish', 'account_manage']

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/auth', component: AuthorizationHostPage },
      ],
    })
    await router.push({ path: '/auth', query })
    await router.isReady()

    const wrapper = mount(AuthorizationHostPage, {
      global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
      attachTo: document.body,
    })
    await flushPromises()
    await flushPromises()
    return { wrapper, router }
  }

  const openDialog = (wrapper: VueWrapper) =>
    wrapper.findAll('dialog').find((d) => d.attributes('open') !== undefined)

  it('照原型渲染平台卡片网格 + 底部提示，进页面不自动弹对话框', async () => {
    const { wrapper } = await mountAuth()

    const text = wrapper.text()
    expect(text).toContain('授权管理')
    expect(wrapper.find('[data-testid="auth-platform-grid"]').exists()).toBe(true)
    // 7 个平台的卡片都在（没账号的显示「未授权」，不伪造已授权）
    expect(wrapper.findAll('.auth-card')).toHaveLength(7)
    expect(text).toContain('授权状态：已授权')
    expect(text).toContain('授权状态：未授权')
    expect(text).toContain('重新授权 / 配置')
    expect(text).toContain('Token 加密存储、权限隔离；授权过期将停止拉取并提醒。')
    // 默认不弹（原型是页面，不是一进就弹框）
    expect(openDialog(wrapper)).toBeUndefined()
    wrapper.unmount()
  })

  it('点某个平台的「重新授权 / 配置」→ 打开对话框并进绑定表单（预选该平台）', async () => {
    const { wrapper } = await mountAuth()

    // Button 的根是 span 外壳，真正可点的 `<button>` 在里面
    const target = wrapper.find('[data-platform="kuaishou"] button')
    expect(target.exists()).toBe(true)
    await target.trigger('click')
    await flushPromises()

    const dialog = openDialog(wrapper)
    expect(dialog, '应打开授权对话框').toBeTruthy()
    // 绑定态：出现「提交授权」按钮，且平台已预选
    expect(dialog!.text()).toContain('提交授权')
    const select = dialog!.find('select').element as HTMLSelectElement
    expect(select.value).toBe('kuaishou')
    wrapper.unmount()
  })

  it('未带 ?platform= 时，授权管理弹窗为原型 2 列平台卡（授权状态 · 有效期 + 重新授权 / 配置）', async () => {
    prime({})
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.tenantId = 'tenant-1'
    session.libraryId = 'lib-1'
    session.capabilities = ['publish', 'account_manage']
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })
    await router.push('/')
    await router.isReady()
    const wrapper = mount(
      { template: '<AuthorizationDialog :open="true" :accounts="accounts" :can-manage="true" />', components: { AuthorizationDialog }, setup: () => ({ accounts: [DOUYIN, { ...XHS, auth_status: 'authorized', auth_expire: '2027-03-12T00:00:00Z' }] }) },
      { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] }, attachTo: document.body },
    )
    await flushPromises()
    expect(wrapper.find('[data-testid="auth-overview-cards"]').exists()).toBe(true)
    expect(wrapper.findAll('.auth__card')).toHaveLength(7)
    expect(wrapper.text()).toContain('授权状态：已授权')
    expect(wrapper.text()).toContain('有效期 2027-01-01')
    expect(wrapper.text()).toContain('重新授权 / 配置')
    expect(wrapper.text()).toContain('关闭')
    wrapper.unmount()
  })

  it('点「重新授权 / 配置」→ 先看该平台已登记账号明细（状态/同步频率/撤销），可进绑定表单', async () => {
    prime({})
    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.tenantId = 'tenant-1'
    session.libraryId = 'lib-1'
    session.capabilities = ['publish', 'account_manage']
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })
    await router.push('/')
    await router.isReady()
    const wrapper = mount(
      { template: '<AuthorizationDialog :open="true" :accounts="accounts" :can-manage="true" />', components: { AuthorizationDialog }, setup: () => ({ accounts: [DOUYIN] }) },
      { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] }, attachTo: document.body },
    )
    await flushPromises()
    await wrapper.find('.auth__card button[data-platform="douyin"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('抖音 已登记账号（1）')
    expect(wrapper.text()).toContain('dy_001')
    expect(wrapper.text()).toContain('同步频率：每天')
    expect(wrapper.text()).toContain('撤销授权')
    await wrapper.findAll('button').find((b) => b.text() === '绑定账号')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('提交授权')
    const select = wrapper.find('select').element as HTMLSelectElement
    expect(select.value).toBe('douyin')
    wrapper.unmount()
  })

  it('`?platform=` 深链（/publish 的「去授权」）→ 自动打开对话框并预选', async () => {
    const { wrapper } = await mountAuth({ platform: 'xiaohongshu' })

    const dialog = openDialog(wrapper)
    expect(dialog).toBeTruthy()
    const select = dialog!.find('select').element as HTMLSelectElement
    expect(select.value).toBe('xiaohongshu')
    wrapper.unmount()
  })
})
