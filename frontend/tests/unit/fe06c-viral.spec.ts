/**
 * FE-06C 契约级单测：只钉「错一次后果重」的五处。
 *
 * 1. 缺 `viral_id` → 可恢复错误，且**一个请求都不发**（绝不猜「列表第一条」）
 * 2. 未完成授权声明 → 导入**不发请求**（版权第一道门在前端先拦）
 * 3. 确认对话框必须出现**版本号 + 版本指纹**，且回传的 `version_hash` 就是该指纹
 * 4. 交接后显示「已提交」，**不得**出现「已进入生产」（202 只是受理）
 * 5. 多版本列表按版本号倒序 + 选中态
 *
 * 另外钉住两件后端事实：
 * - 指纹算法与后端 `hashlib.sha256(adapted_script.encode()).hexdigest()` 一致
 * - `VR-05` 的交接请求带稳定的 `Idempotency-Key`（连点不会建两个生产任务）
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import ViralPage from '@/pages/viral/ViralPage.vue'
import ViralReportPage from '@/pages/viral-report/ViralReportPage.vue'
import ViralResultPage from '@/pages/viral-result/ViralResultPage.vue'
import { sha256Hex, versionFingerprint } from '@/features/rewrite-viral/viralRewrite'
import type {
  ViralItemView,
  ViralRunAccepted,
  ViralVersionSummaryView,
  ViralVersionView,
} from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

// ---------------------------------------------------------------------------
// 造数据（字段对齐后端白名单，多一个都会 422）
// ---------------------------------------------------------------------------

const ADAPTED = '开场三秒抛出反常识结论。\n中段用对比撑住可信度。\n结尾一句行动号召。'

function makeItem(overrides: Partial<ViralItemView> = {}): ViralItemView {
  return {
    viral_id: 'vir-1',
    library_id: 'lib-1',
    business_node_id: 'node-1',
    import_type: 'url',
    source_url: 'https://example.com/viral/1',
    structure: { status: 'structured', hook: '反常识开场', rhythm: '快切' },
    hooks: ['反常识结论', '对比数据'],
    adapted_script: null,
    status: 'adapted',
    degrades: [],
    compliance_confirmed: true,
    infringement_risk: false,
    rights_declared: true,
    source_revision: '2',
    source_hash: 'f'.repeat(64),
    current_version_id: 'ver-2',
    error_code: null,
    deleted_at: null,
    created_at: '2026-12-11T01:00:00Z',
    revision: '3',
    ...overrides,
  }
}

function makeSummary(overrides: Partial<ViralVersionSummaryView> = {}): ViralVersionSummaryView {
  return {
    version_id: 'ver-2',
    version_no: 2,
    status: 'draft',
    write_style: '口播解说',
    producible: true,
    confirmed_at: null,
    created_at: '2026-12-11T02:00:00Z',
    ...overrides,
  }
}

function makeVersion(overrides: Partial<ViralVersionView> = {}): ViralVersionView {
  return {
    version_id: 'ver-2',
    viral_id: 'vir-1',
    version_no: 2,
    adapted_script: ADAPTED,
    write_style: '口播解说',
    target_platform: '抖音',
    producible: true,
    status: 'draft',
    confirmed_by: null,
    confirmed_at: null,
    model_version_id: null,
    knowledge_ids: [],
    source_snapshot: { rewrite_output: { sha256: 'a'.repeat(64) } },
    created_at: '2026-12-11T02:00:00Z',
    revision: '1',
    ...overrides,
  }
}

/** `VR-01` 202 受理回执：严格 `RunAccepted`，**没有 `viral_id`**（`31` §4/§27）。 */
function makeRunAccepted(overrides: Partial<ViralRunAccepted> = {}): ViralRunAccepted {
  return {
    owner_service: 'viral',
    run_id: 'run-imp-1',
    command_id: 'run:viral-import-key-00000001',
    status_url: '/api/v1/viral/runs/run-imp-1',
    events_url: '/api/v1/viral/runs/run-imp-1/events',
    status: 'queued',
    revision: '2',
    ...overrides,
  }
}

/** run 观测快照（`GET /api/v1/viral/runs/{run_id}`）。 */
function makeRunSnapshot(overrides: Record<string, unknown> = {}) {
  return {
    owner_service: 'viral',
    run_id: 'run-imp-1',
    status: 'succeeded',
    run_type: 'viral_analyze',
    stage: null,
    progress: 100,
    last_event_seq: '1',
    revision: '3',
    error_code: null,
    terminal: true,
    created_at: '2026-12-21T01:00:00Z',
    updated_at: '2026-12-21T01:00:01Z',
    ...overrides,
  }
}

interface ResultFixture {
  item: ViralItemView
  versions: ViralVersionSummaryView[]
  detail: ViralVersionView
}

function primeResult(fixture: ResultFixture): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/viral/viral-items/vir-1') {
      return fixture.item
    }
    if (path === '/api/v1/viral/viral-items/vir-1/versions') {
      return { items: [...fixture.versions], next_cursor: null }
    }
    if (path.startsWith('/api/v1/viral/viral-versions/')) {
      const id = path.split('/api/v1/viral/viral-versions/')[1]
      const hit = fixture.versions.find((version) => version.version_id === id)
      return { ...fixture.detail, version_id: id ?? fixture.detail.version_id, version_no: hit?.version_no ?? fixture.detail.version_no }
    }
    throw new Error(`unexpected path ${path}`)
  })
}

/** 导入页要读两种列表：业务节点 + 历史素材。 */
function primeViralList(): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/business-nodes') {
      return {
        items: [
          {
            node_id: 'node-1',
            library_id: 'lib-1',
            parent_node_id: null,
            node_type_code: 'campaign',
            display_name: '双十一',
            profile_kind: null,
            attributes: {},
            sort_order: 0,
            revision: '1',
            tree_revision: '1',
          },
        ],
        next_cursor: null,
      }
    }
    if (path === '/api/v1/viral/viral-items') {
      return { items: [], next_cursor: null }
    }
    if (path.startsWith('/api/v1/viral/runs/')) {
      return makeRunSnapshot()
    }
    throw new Error(`unexpected path ${path}`)
  })
}

function baseSession(): void {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  // VR-01 导入按 `31:155` 要求 plan_manage；其余 viral 读写仍需 content_edit
  session.capabilities = ['content_edit', 'plan_manage']
  // 写凭据：真实登录会带 csrf_token；缺它会命中「会话写凭据已失效」前置提示
  session.csrfToken = 'csrf-test-token'
}

async function mountPage(
  component: unknown,
  path: string,
  query: Record<string, string> = {},
) {
  baseSession()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/viral', name: 'viral', component: ViralPage },
      { path: '/viral/report', name: 'viral-report', component: ViralReportPage },
      { path: '/viral/result', name: 'viral-result', component: ViralResultPage },
    ],
  })
  await router.push({ path, query })
  const wrapper = mount(component as never, {
    global: { plugins: [router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

function findByText(wrapper: Awaited<ReturnType<typeof mountPage>>, text: string) {
  return wrapper.findAll('button').find((button) => button.text().includes(text))
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
})

// ---------------------------------------------------------------------------

describe('指纹：与后端 hashlib.sha256 逐字节一致', () => {
  it('sha256("abc") 是标准向量', () => {
    expect(sha256Hex('abc')).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    )
  })

  it('空串与中文都算得出稳定指纹', () => {
    expect(sha256Hex('')).toBe(
      'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    )
    expect(versionFingerprint({ adapted_script: ADAPTED })).toHaveLength(64)
  })
})

describe('入口：缺 viral_id 不猜', () => {
  it('/viral/report 缺 viral_id → 可恢复错误，零请求', async () => {
    const wrapper = await mountPage(ViralReportPage, '/viral/report')
    expect(wrapper.text()).toContain('缺少 viral_id')
    expect(wrapper.text()).toContain('返回爆款导入页')
    expect(getMock).not.toHaveBeenCalled()
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('/viral/result 缺 viral_id → 可恢复错误，零请求', async () => {
    const wrapper = await mountPage(ViralResultPage, '/viral/result')
    expect(wrapper.text()).toContain('缺少 viral_id')
    expect(getMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

describe('导入：合规勾选是硬门槛（原型 `viralProduce` 绕过合规是 P0，本页不许复刻）', () => {
  it('未勾选合规声明 → 点「导入并拆解」与页头「开始仿写」都不发请求，并给出原因', async () => {
    primeViralList()
    const wrapper = await mountPage(ViralPage, '/viral')

    const importButton = findByText(wrapper, '导入并拆解')
    expect(importButton?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('需先确认合规声明')

    await importButton?.trigger('click')
    await flushPromises()

    // 两个入口共用同一个门槛：页头按钮同样不可点
    const headButton = findByText(wrapper, '开始仿写')
    expect(headButton?.attributes('disabled')).toBeDefined()
    await headButton?.trigger('click')
    await flushPromises()

    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('勾选合规但没填链接 → 仍然不发请求，并指出缺链接', async () => {
    primeViralList()
    const wrapper = await mountPage(ViralPage, '/viral')

    await wrapper.find('#viral-compliance').setValue(true)
    await flushPromises()

    const importButton = findByText(wrapper, '导入并拆解')
    expect(importButton?.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('请粘贴爆款链接')

    await importButton?.trigger('click')
    await flushPromises()
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('勾选合规 + 填链接 → 真发 VR-01，带权利声明/模型/报价与稳定幂等键', async () => {
    primeViralList()
    postMock.mockResolvedValue(makeRunAccepted())
    const wrapper = await mountPage(ViralPage, '/viral')

    await wrapper.find('#viral-compliance').setValue(true)
    await wrapper.find('#viral-link').setValue('https://www.douyin.com/video/7300000000000000000')
    await flushPromises()

    const importButton = findByText(wrapper, '导入并拆解')
    expect(importButton?.attributes('disabled')).toBeUndefined()
    await importButton?.trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      {
        import_type: string
        source_url: string
        rights_declaration: Record<string, unknown>
        model_version_id: string
        quote: Record<string, unknown>
        compliance_confirmed: boolean
      },
      { idempotencyKey?: string },
    ]
    expect(path).toBe('/api/v1/viral/viral-items')
    expect(body.import_type).toBe('url')
    expect(body.source_url).toBe('https://www.douyin.com/video/7300000000000000000')
    expect(body.compliance_confirmed).toBe(true)
    expect(Object.keys(body.rights_declaration).length).toBeGreaterThan(0)
    // `31:155` 必填：model_version_id / quote
    expect(body.model_version_id).toBeTruthy()
    expect(body.quote).toMatchObject({ action: 'viral.import' })
    // Idempotency-Key 必填且稳定（同一来源重试复用同一个键）
    expect(options.idempotencyKey).toMatch(/^viral-import:[0-9a-f]{40}$/)

    // 202 严格 RunAccepted：没有 viral_id 也不报错，按 run 观测追踪状态
    expect(wrapper.text()).toContain('已受理导入')
    expect(wrapper.text()).toContain('run-imp-1')
    expect(wrapper.text()).not.toContain('不会有拆解结果')
    expect(wrapper.text()).not.toContain('端口未注册')
    wrapper.unmount()
  })

  it('run 终态失败 E7001 → 页面提示需补文案，不假装已拆解', async () => {
    getMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/business-nodes') {
        return {
          items: [
            {
              node_id: 'node-1',
              library_id: 'lib-1',
              parent_node_id: null,
              node_type_code: 'campaign',
              display_name: '双十一',
              profile_kind: null,
              attributes: {},
              sort_order: 0,
              revision: '1',
              tree_revision: '1',
            },
          ],
          next_cursor: null,
        }
      }
      if (path === '/api/v1/viral/viral-items') {
        return { items: [], next_cursor: null }
      }
      if (path.startsWith('/api/v1/viral/runs/')) {
        return makeRunSnapshot({
          status: 'failed',
          progress: 0,
          error_code: 'E7001',
          terminal: true,
        })
      }
      throw new Error(`unexpected path ${path}`)
    })
    postMock.mockResolvedValue(makeRunAccepted())
    const wrapper = await mountPage(ViralPage, '/viral')

    await wrapper.find('#viral-compliance').setValue(true)
    await wrapper.find('#viral-link').setValue('https://www.douyin.com/video/7300000000000000001')
    await flushPromises()
    await findByText(wrapper, '导入并拆解')?.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).toContain('需补充文案')
    wrapper.unmount()
  })

  it('页面不出现英文原始状态枚举（queued/running/succeeded/failed/pending/archived）', async () => {
    primeViralList()
    const wrapper = await mountPage(ViralPage, '/viral')
    const text = wrapper.text()
    for (const raw of ['queued', 'running', 'succeeded', 'failed', 'pending', 'archived']) {
      expect(text).not.toContain(raw)
    }
    wrapper.unmount()
  })
})

describe('确认：锁到版本 + 指纹', () => {
  it('对话框显示版本号与版本指纹，并按该指纹提交', async () => {
    primeResult({
      item: makeItem(),
      versions: [makeSummary()],
      detail: makeVersion(),
    })
    const wrapper = await mountPage(ViralResultPage, '/viral/result', { viral_id: 'vir-1' })

    await findByText(wrapper, '确认 v2')?.trigger('click')
    await flushPromises()

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('确认版本 v2')
    expect(dialog.text()).toContain(versionFingerprint({ adapted_script: ADAPTED }).slice(0, 8))

    // 勾选合规确认后提交（必须在对话框内点，页面上的同名按钮只是打开对话框）
    await dialog.find('input[type="checkbox"]').setValue(true)
    postMock.mockResolvedValue(makeVersion({ status: 'confirmed', confirmed_at: '2026-12-11T03:00:00Z' }))
    await dialog
      .findAll('button')
      .find((button) => button.text().includes('确认 v2'))
      ?.trigger('click')
    await flushPromises()

    const [path, body] = postMock.mock.calls[0] as [string, { version_hash: string }]
    expect(path).toBe('/api/v1/viral/viral-versions/ver-2/confirmations')
    expect(body.version_hash).toBe(versionFingerprint({ adapted_script: ADAPTED }))
    wrapper.unmount()
  })
})

describe('交接：只说「已提交」，不说「已进入生产」', () => {
  it('提交后展示 202 受理，带幂等键', async () => {
    primeResult({
      item: makeItem(),
      versions: [makeSummary({ status: 'confirmed', confirmed_at: '2026-12-11T03:00:00Z' })],
      detail: makeVersion({ status: 'confirmed', confirmed_at: '2026-12-11T03:00:00Z' }),
    })
    const wrapper = await mountPage(ViralResultPage, '/viral/result', { viral_id: 'vir-1' })

    // 报价来自 AC-12（服务端），前端不造点数
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/account/points-quotes') {
        return {
          quote_id: 'q-1',
          action: 'viral.production_handoff',
          cost_points: 12,
          pricing_policy_id: 'pp-1',
          input_hash: 'x'.repeat(16),
          model_version_id: null,
          expires_at: '2026-12-11T03:05:00Z',
          signature: 'sig',
        }
      }
      if (path === '/api/v1/viral/viral-versions/ver-2/production-handoffs') {
        return {
          vv_id: 'vv-1',
          viral_id: 'vir-1',
          version_id: 'ver-2',
          status: 'pending',
          task_id: 'task-9',
          item_url: '/api/v1/viral/viral-items/vir-1',
          owner_service: 'production',
          run_id: 'vv-1',
          status_url: '/api/v1/viral/viral-videos/vv-1/status',
          events_url: '/api/v1/viral/viral-videos/vv-1/events',
        }
      }
      throw new Error(`unexpected post ${path}`)
    })

    await findByText(wrapper, '交接生产')?.trigger('click')
    await flushPromises()
    await flushPromises()

    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('12')

    await dialog.find('input[type="checkbox"]').setValue(true)
    await dialog
      .findAll('button')
      .find((button) => button.text().includes('提交交接'))
      ?.trigger('click')
    await flushPromises()
    await flushPromises()

    const paths = postMock.mock.calls.map((call) => call[0] as string)
    expect(paths).toContain('/api/v1/account/points-quotes')
    expect(paths).toContain('/api/v1/viral/viral-versions/ver-2/production-handoffs')

    const handoffCall = postMock.mock.calls.find(
      (call) => call[0] === '/api/v1/viral/viral-versions/ver-2/production-handoffs',
    ) as [string, { quote: Record<string, unknown>; confirmed: boolean }, { idempotencyKey: string }]
    expect(handoffCall[1].confirmed).toBe(true)
    expect(handoffCall[1].quote).toEqual({
      pricing_policy_id: 'pp-1',
      quoted_points: 12,
      quote_id: 'q-1',
    })
    expect(handoffCall[2].idempotencyKey).toBe('viral-handoff:ver-2')

    expect(wrapper.text()).toContain('已提交')
    expect(wrapper.text()).not.toContain('已进入生产')
    wrapper.unmount()
  })
})

describe('多版本：倒序 + 选中态', () => {
  it('后端乱序返回也按版本号倒序，默认选中最新一版', async () => {
    primeResult({
      item: makeItem(),
      versions: [
        makeSummary({ version_id: 'ver-1', version_no: 1, status: 'superseded' }),
        makeSummary({ version_id: 'ver-3', version_no: 3 }),
        makeSummary({ version_id: 'ver-2', version_no: 2 }),
      ],
      detail: makeVersion(),
    })
    const wrapper = await mountPage(ViralResultPage, '/viral/result', { viral_id: 'vir-1' })

    const cards = wrapper.findAll('.result__version')
    expect(cards.map((card) => card.text().match(/v\d+/)?.[0])).toEqual(['v3', 'v2', 'v1'])
    expect(cards[0]?.classes()).toContain('result__version--selected')

    await cards[2]?.trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.result__version')[2]?.classes()).toContain('result__version--selected')
    wrapper.unmount()
  })
})
