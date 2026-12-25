/**
 * 卡 6.1（AI-06 异步合规检查的前端适配）：服务端判定链路。
 *
 * ## 这组断言在防什么
 *
 * 1. **202 ≠ 通过**：只有轮询到的 `SafetyReviewView.decision` 才是结论，
 *    受理态与「没有结论」都不能被渲染成通过。
 * 2. **reject / needs_review 的 run 是 `failed`**（`run_executor._DECISION_TO_RUN`），
 *    所以「先看 result 再看终态」的顺序一旦反过来，明确判定会被误报成任务失败。
 * 3. **503 `E0011` 如实上屏**（当前后端 `SERVER_ACTION_POINTS` 为空，受理恒 503），
 *    不降级成本地通过、不静默跳过。
 * 4. **轮询有上限**：永远不终结的任务必须在 `COMPLIANCE_POLL_MAX_ATTEMPTS` 次后停，
 *    并且返回 `timeout` 而不是「通过」。
 *
 * 断言全部走真实模块（`complianceClient.ts` / `PlanningPage.vue`），
 * 只 mock 传输层 `api`——把实现重抄进测试等于测试自己。
 */

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'
import type { Mock } from 'vitest'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import { errorCodeLabel, errorCodeWithRaw } from '@/shared/lib/errorLabels'
import PlanningPage from '@/pages/planning/PlanningPage.vue'
import {
  COMPLIANCE_POLL_MAX_ATTEMPTS,
  getComplianceTask,
  submitComplianceCheck,
} from '@/features/plan-calendar/complianceClient'
import type {
  ComplianceDecision,
  ComplianceTaskView,
  ComplianceViolation,
  SafetyReviewView,
} from '@/features/plan-calendar/complianceClient'
import type { BrandView, ContentItemView, PlanView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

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
      this.dispatchEvent(new Event('close'))
    }
  }
})

// ---------------------------------------------------------------------------
// 夹具：逐字段对齐后端 DTO（`ai_paths.py` / `application/compliance.py`）
// ---------------------------------------------------------------------------

const VIOLATION: ComplianceViolation = {
  violation_id: 'vio-1',
  rule_id: 'brand.banned_words',
  target_ref: 'plan:plan-1',
  locator: { kind: 'text', char_start: 0, char_end: 2 },
  severity: 'high',
  safe_message: '命中了品牌禁用词「最强」',
  remediation: '改成可举证的表述，去掉绝对化用语',
}

function review(decision: ComplianceDecision, violations: ComplianceViolation[] = []): SafetyReviewView {
  return {
    schema_version: 'safety-review.v1',
    source_ref: 'plan:plan-1',
    context_hash: 'ctx-hash-1',
    rule_refs: ['brand.banned_words'],
    evaluated_at: '2026-12-01T00:00:00+08:00',
    decision_hash: 'decision-hash-1',
    decision,
    compliance_score: null,
    score_method_ref: null,
    checks: [
      {
        rule_id: 'brand.banned_words',
        status: decision === 'allow' ? 'pass' : 'fail',
        reason: '',
      },
    ],
    violations,
    next_violation_cursor: null,
  }
}

function taskView(overrides: Partial<ComplianceTaskView> = {}): ComplianceTaskView {
  return {
    task_id: 'run-compliance-1',
    status: 'queued',
    stage: null,
    progress: 0,
    run_id: 'run-compliance-1',
    run_status: 'queued',
    error_code: null,
    retryable: false,
    result_ref: null,
    result: null,
    reconcile_hint: null,
    ...overrides,
  }
}

const ACCEPTED = {
  owner_service: 'asset' as const,
  run_id: 'run-compliance-1',
  task_id: 'run-compliance-1',
  status: 'queued' as const,
  run_status: 'queued',
  status_url: '/api/v1/asset/runs/run-compliance-1',
  events_url: '/api/v1/asset/runs/run-compliance-1/events',
  result_url: '/api/v1/ai/tasks/run-compliance-1',
}

/** 503 `E0011`：当前部署的真实返回（缺服务端定价，建 run 之前就拦下）。 */
function policyMissing(): ApiError {
  return new ApiError({
    kind: 'http',
    httpStatus: 503,
    code: 'E0011',
    message: '此能力的策略或定价尚未开通，暂不受理合规检查',
    data: { reason: 'POLICY_MISSING' },
  })
}

// ---------------------------------------------------------------------------
// 一、客户端：提交 + 轮询
// ---------------------------------------------------------------------------

describe('complianceClient：提交与轮询', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    getMock.mockReset()
    postMock.mockReset()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('提交走 POST /api/v1/ai/compliance/check，并带幂等键', async () => {
    postMock.mockResolvedValue({ ...ACCEPTED })
    const accepted = await submitComplianceCheck({
      target: { kind: 'text', text: '冷萃咖啡' },
      brand_id: 'node-brand-1',
    })

    expect(accepted.status).toBe('queued')
    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0] as [string, Record<string, unknown>, Record<string, unknown>]
    expect(path).toBe('/api/v1/ai/compliance/check')
    expect(body).toEqual({ target: { kind: 'text', text: '冷萃咖啡' }, brand_id: 'node-brand-1' })
    // 写请求必须带幂等键，否则超时重试会被当成两次检查
    expect(options.idempotencyKey).toBe(true)
  })

  it('202 只表示受理：先 queued 再 done + allow，才给出「通过」判定', async () => {
    getMock
      .mockResolvedValueOnce(taskView({ status: 'compliance', stage: 'compliance', run_status: 'running', progress: 50 }))
      .mockResolvedValueOnce(
        taskView({
          status: 'done',
          stage: 'compliance',
          progress: 100,
          run_status: 'succeeded',
          result_ref: 'audit-1',
          result: review('allow'),
        }),
      )

    const pending = getComplianceTask('run-compliance-1')
    await vi.advanceTimersByTimeAsync(1000)
    const outcome = await pending

    expect(outcome.kind).toBe('decided')
    if (outcome.kind !== 'decided') {
      throw new Error('unreachable')
    }
    expect(outcome.review.decision).toBe('allow')
    expect(getMock).toHaveBeenCalledTimes(2)
    // 服务端 202 给的 result_url 优先于本地拼的路径
    expect(getMock.mock.calls[0]?.[0]).toBe('/api/v1/ai/tasks/run-compliance-1')
  })

  it('reject：run 是 failed + E2002（规则命中），但判定仍是 reject（不能被当成任务失败）', async () => {
    getMock.mockResolvedValue(
      taskView({
        status: 'failed',
        stage: 'compliance',
        progress: 100,
        run_status: 'failed',
        error_code: 'E2002',
        result_ref: 'audit-1',
        result: review('reject', [VIOLATION]),
      }),
    )

    const outcome = await getComplianceTask('run-compliance-1')

    expect(outcome.kind).toBe('decided')
    if (outcome.kind !== 'decided') {
      throw new Error('unreachable')
    }
    expect(outcome.review.decision).toBe('reject')
    expect(outcome.review.violations).toHaveLength(1)
    expect(getMock).toHaveBeenCalledTimes(1)
  })

  it('needs_review：判定是「待人工复核」，不是通过', async () => {
    getMock.mockResolvedValue(
      taskView({
        status: 'failed',
        stage: 'compliance',
        progress: 100,
        run_status: 'failed',
        error_code: 'E1002',
        result: review('needs_review'),
      }),
    )

    const outcome = await getComplianceTask('run-compliance-1')

    expect(outcome.kind).toBe('decided')
    if (outcome.kind !== 'decided') {
      throw new Error('unreachable')
    }
    expect(outcome.review.decision).toBe('needs_review')
  })

  it('终结但没有判定 → inconclusive（不是通过，也不是「还在跑」）', async () => {
    getMock.mockResolvedValue(
      taskView({ status: 'failed', stage: 'compliance', run_status: 'failed', error_code: 'E0007' }),
    )

    const outcome = await getComplianceTask('run-compliance-1')

    expect(outcome.kind).toBe('inconclusive')
    if (outcome.kind !== 'inconclusive') {
      throw new Error('unreachable')
    }
    expect(outcome.task.error_code).toBe('E0007')
  })

  it('永远不终结 → 到上限就停，返回 timeout（不当成通过）', async () => {
    getMock.mockResolvedValue(
      taskView({ status: 'compliance', stage: 'compliance', run_status: 'running', progress: 50 }),
    )

    const pending = getComplianceTask('run-compliance-1')
    await vi.advanceTimersByTimeAsync(60_000)
    const outcome = await pending

    expect(outcome.kind).toBe('timeout')
    // 有上限：12 次 GET 后不再打后端（不能无限轮询）
    expect(getMock).toHaveBeenCalledTimes(COMPLIANCE_POLL_MAX_ATTEMPTS)
  })

  it('拿到的不是合规任务（素材解析分支带 updated_at）→ 报错，不猜', async () => {
    getMock.mockResolvedValue({ task_id: 'parse-1', status: 'running', updated_at: '2026-12-01T00:00:00+08:00' })

    await expect(getComplianceTask('parse-1')).rejects.toBeInstanceOf(ApiError)
  })

  it('错误码人话走 errorLabels（E0011 / E2002 / E3003 都可读，原码只在括注）', () => {
    expect(errorCodeLabel('E0011')).toContain('该能力还没有配置')
    // 当前 AI-06 的 reject 走 E2002（自动规则命中）；E3003 是已确认的人工审核不通过，
    // 两个码的映射都必须有效——不能因为口径调整就删掉 E3003
    expect(errorCodeLabel('E2002')).toBe('内容不符合当前品牌规则')
    expect(errorCodeWithRaw('E2002')).toBe('内容不符合当前品牌规则（E2002）')
    expect(errorCodeLabel('E3003')).toBe('内容审核未通过，请修改后重新提交')
    expect(errorCodeWithRaw('E3003')).toBe('内容审核未通过，请修改后重新提交（E3003）')
    // 未登记的业务码不编造，原码兜底
    expect(errorCodeWithRaw('E9999')).toBe('原因未知（E9999）')
  })
})

// ---------------------------------------------------------------------------
// 二、页面：确认规划时真的走服务端检查，并按判定渲染
// ---------------------------------------------------------------------------

const PLAN: PlanView = {
  plan_id: 'plan-1',
  product_stage: '',
  audience: '',
  scenes: [],
  selling_points: [],
  content_style: {},
  platforms: [],
  plan_period: '2026-12-01..2026-12-07',
  period_start: '2026-12-01',
  period_end: '2026-12-07',
  status: 'draft',
  budget: null,
  pricing_currency: null,
  knowledge_ids: [],
  brand_constraints: null,
  custom_fields: {},
  workflow_run_id: null,
  revision: '1',
  confirmed_at: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-01T00:00:00+08:00',
}

const ITEM: ContentItemView = {
  content_id: 'content-1',
  plan_id: 'plan-1',
  schedule_date: '2026-12-02',
  content_type: 'video',
  title: '已写脚本的一条',
  status: 'draft',
  current_script_revision_id: 'rev-1',
  confirmed_script_revision_id: null,
  requires_reconfirmation: false,
  revision: '1',
  updated_at: '2026-12-02T00:00:00+08:00',
}

const BRAND: BrandView = {
  brand_id: 'node-brand-1',
  slogan: null,
  tone_tags: [],
  target_audience: null,
  banned_words_zh: [],
  banned_words_en: [],
  brand_colors: [],
  font_spec: null,
  logo_rules: { name: '星河咖啡' },
  auth_channels: [],
  industry: null,
  revision: '1',
  tree_revision: null,
  created_at: '2026-12-01T00:00:00+08:00',
  updated_at: '2026-12-01T00:00:00+08:00',
}

const CONFIRM_PATH = '/api/v1/plan/content-items/content-1/confirmations'

interface Primed {
  /** 提交时的失败（如 503 `E0011`）。 */
  submitError?: ApiError
  /** 依次返回的任务视图；最后一个会一直重复。 */
  tasks?: ComplianceTaskView[]
}

function primeApis(primed: Primed = {}): { tasks: ComplianceTaskView[] } {
  const queue = [...(primed.tasks ?? [taskView({ status: 'done', run_status: 'succeeded', result: review('allow') })])]

  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/plans') {
      return { items: [{ ...PLAN }], next_cursor: null }
    }
    if (path === '/api/v1/plan/content-items') {
      return { items: [{ ...ITEM }], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return {
        items: [
          {
            node_id: 'node-brand-1',
            library_id: 'lib-1',
            parent_node_id: null,
            node_type_code: 'brand',
            display_name: '星河咖啡',
            profile_kind: 'brand',
            attributes: {},
            sort_order: 1,
            revision: '1',
            tree_revision: '1',
          },
        ],
        next_cursor: null,
      }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/brands') {
      return { items: [{ ...BRAND }], next_cursor: null }
    }
    if (path === '/api/v1/plan/script-revisions/rev-1') {
      return { script_revision_id: 'rev-1', content_id: 'content-1', content_hash: 'hash-1' }
    }
    if (path === ACCEPTED.result_url) {
      // 队列里最后一个重复使用：超时用例就是要它一直不终结
      return queue.length > 1 ? (queue.shift() as ComplianceTaskView) : queue[0]
    }
    throw new Error(`unexpected GET ${path}`)
  })

  postMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/ai/compliance/check') {
      if (primed.submitError) {
        throw primed.submitError
      }
      return { ...ACCEPTED }
    }
    if (path === CONFIRM_PATH) {
      return { content_id: 'content-1', confirmed_script_revision_id: 'rev-1' }
    }
    throw new Error(`unexpected POST ${path}`)
  })

  return { tasks: queue }
}

async function mountPage(): Promise<{ wrapper: VueWrapper }> {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit', 'data_view_export']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/plan', name: 'plan', component: { template: '<div />' } },
      { path: '/generate', name: 'generate', component: { template: '<div />' } },
      { path: '/brands', name: 'brands', component: { template: '<div />' } },
    ],
  })
  await router.push('/plan')
  await router.isReady()

  const wrapper = mount(PlanningPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  await flushPromises()
  return { wrapper }
}

function confirmButton(wrapper: VueWrapper) {
  const found = wrapper.findAll('button').find((button) => button.text().includes('确认规划并进入生产'))
  if (!found) {
    throw new Error('找不到按钮：确认规划并进入生产')
  }
  return found
}

async function clickConfirm(wrapper: VueWrapper): Promise<void> {
  await confirmButton(wrapper).trigger('click')
  await flushPromises()
  await flushPromises()
  await flushPromises()
}

describe('/plan：确认规划时走 AI-06 服务端检查', () => {
  beforeEach(() => {
    queryClient.clear()
    getMock.mockReset()
    postMock.mockReset()
    vi.restoreAllMocks()
    vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('allow → 提示「通过」且写明不是发布批准，确认照常继续', async () => {
    primeApis({
      tasks: [
        taskView({ status: 'done', stage: 'compliance', progress: 100, run_status: 'succeeded', result: review('allow') }),
      ],
    })
    const { wrapper } = await mountPage()

    await wrapper.find('#plan-selling').setValue('冷萃咖啡 · 晨间通勤')
    await flushPromises()
    await clickConfirm(wrapper)

    const panel = wrapper.find('[data-testid="plan-server-compliance"]')
    expect(panel.exists()).toBe(true)
    expect(panel.attributes('data-phase')).toBe('decided')
    expect(panel.text()).toContain('服务端合规检查通过')
    // 用途必须写死：只覆盖这段输入文本，不是发布批准
    expect(panel.text()).toContain('不是发布批准')

    // 判定通过 → 逐条确认真的发生了
    expect(postMock.mock.calls.map((call) => call[0])).toContain(CONFIRM_PATH)
    wrapper.unmount()
  })

  it('reject → 展示 rule_id / safe_message / remediation，并拦住继续确认', async () => {
    primeApis({
      tasks: [
        taskView({
          status: 'failed',
          stage: 'compliance',
          progress: 100,
          run_status: 'failed',
          error_code: 'E2002',
          result: review('reject', [VIOLATION]),
        }),
      ],
    })
    const { wrapper } = await mountPage()

    await wrapper.find('#plan-selling').setValue('冷萃咖啡 · 晨间通勤')
    await flushPromises()
    await clickConfirm(wrapper)

    const panel = wrapper.find('[data-testid="plan-server-compliance"]')
    expect(panel.attributes('data-phase')).toBe('decided')
    expect(panel.attributes('role')).toBe('alert')
    expect(panel.text()).toContain('服务端合规检查未通过')
    expect(panel.text()).toContain('brand.banned_words')
    expect(panel.text()).toContain(VIOLATION.safe_message)
    expect(panel.text()).toContain(VIOLATION.remediation)
    // 拦住继续：一条确认都不许发
    expect(postMock.mock.calls.map((call) => call[0])).not.toContain(CONFIRM_PATH)
    wrapper.unmount()
  })

  it('needs_review → 待人工复核，不当作通过', async () => {
    primeApis({
      tasks: [
        taskView({
          status: 'failed',
          stage: 'compliance',
          progress: 100,
          run_status: 'failed',
          error_code: 'E1002',
          result: review('needs_review'),
        }),
      ],
    })
    const { wrapper } = await mountPage()

    await wrapper.find('#plan-selling').setValue('冷萃咖啡 · 晨间通勤')
    await flushPromises()
    await clickConfirm(wrapper)

    const panel = wrapper.find('[data-testid="plan-server-compliance"]')
    expect(panel.text()).toContain('需要人工复核')
    expect(panel.text()).toContain('不等于通过')
    expect(panel.text()).not.toContain('服务端合规检查通过')
    wrapper.unmount()
  })

  it('503 E0011 → 明说未开通（定价未配置）、请联系管理员，不降级成本地通过', async () => {
    primeApis({ submitError: policyMissing() })
    const { wrapper } = await mountPage()

    await wrapper.find('#plan-selling').setValue('冷萃咖啡 · 晨间通勤')
    await flushPromises()
    await clickConfirm(wrapper)

    const panel = wrapper.find('[data-testid="plan-server-compliance"]')
    expect(panel.attributes('data-phase')).toBe('not_enabled')
    expect(panel.text()).toContain('该能力尚未开通（定价未配置），请联系管理员')
    expect(panel.text()).toContain('E0011')
    // 原码的人话解释走同一张表，放在 title 里（正文只留结论句）
    expect(panel.attributes('title')).toContain('该能力还没有配置')
    // 三句都不许出现：不能假装通过，也不能说成系统故障
    expect(panel.text()).not.toContain('服务端合规检查通过')
    expect(panel.text()).not.toContain('已通过')
    // 未开通不是「不通过」，不能把用户的确认流程卡死
    expect(postMock.mock.calls.map((call) => call[0])).toContain(CONFIRM_PATH)
    wrapper.unmount()
  })

  it('终结但无判定 → 明说「未完成 / 不代表通过」，不当通过', async () => {
    primeApis({
      tasks: [taskView({ status: 'failed', stage: 'compliance', run_status: 'failed', error_code: 'E0007' })],
    })
    const { wrapper } = await mountPage()

    await wrapper.find('#plan-selling').setValue('冷萃咖啡 · 晨间通勤')
    await flushPromises()
    await clickConfirm(wrapper)

    const panel = wrapper.find('[data-testid="plan-server-compliance"]')
    expect(panel.attributes('data-phase')).toBe('error')
    expect(panel.text()).toContain('不代表通过')
    // 用户可见处只给人话，内部错误码不展示在页面上（原码不在可见文本里）
    expect(panel.text()).toContain('依赖的服务暂时不可用')
    expect(panel.text()).not.toContain('E0007')
    wrapper.unmount()
  })
})
