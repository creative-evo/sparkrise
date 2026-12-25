/**
 * FE 范围切换面板（`AC-05` / `AC-06`）——`UE-fe-12` 回归守卫。
 *
 * 缺陷原文：登录后 `/assets` 停在「请先选择素材库」、`/brands` 每页 400、
 * 建计划报「会话未选中工作区」；壳里只**只读展示**范围，全仓没有一处调用
 * `context.switchScope`。所以本文件守三件事：
 *
 * 1. 壳的面板必须渲染出租户 / 工作空间 / 素材库三个槽位（用户要看得见入口）
 * 2. 点选/选下拉**真的**调用 `switchScope`，且请求体三层完整、数值正确
 * 3. **只有一个候选时自动选中**——这条是本缺陷的关键回归守卫：
 *    很多部署只有一个租户一个库，只做下拉等于没修
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import WorkspaceShell from '@/app/layouts/WorkspaceShell.vue'
import LibrariesPage from '@/pages/libraries/LibrariesPage.vue'
import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import type {
  ContextSelectionResult,
  LibraryView,
  TenantSummary,
  WorkspaceBrief,
} from '@/shared/api/types'

// ---------------------------------------------------------------------------
// 假后端
// ---------------------------------------------------------------------------

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

interface SelectionCall {
  tenant_id: string
  workspace_id: string | null
  library_id: string | null
  business_node_id?: string | null
}

const tenant = (id: string, name: string): TenantSummary => ({
  tenant_id: id,
  name,
  status: 'active',
  revision: '1',
})

const workspace = (id: string, name: string): WorkspaceBrief => ({
  workspace_id: id,
  name,
  status: 'active',
  revision: '1',
})

const library = (id: string, name: string): LibraryView => ({
  library_id: id,
  library_name: name,
  description: null,
  status: 'enabled',
  revision: '1',
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-01T00:00:00+00:00',
})

interface Backend {
  tenants: TenantSummary[]
  workspaces: WorkspaceBrief[]
  libraries: LibraryView[]
}

/** 记录每一次 `AC-05` 请求体：断言「点一下真的切了范围」靠它。 */
let selectionCalls: SelectionCall[] = []

/** 按路径分派的 fetch 桩；`AC-05` 回显请求体（后端逐层核验后就是这么回的）。 */
function stubBackend(backend: Backend): void {
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = (init?.method ?? 'GET').toUpperCase()
    const rawBody = typeof init?.body === 'string' ? init.body : null

    if (url.includes('/account/tenants')) {
      return jsonResponse(200, { items: backend.tenants, next_cursor: null })
    }

    if (url.includes('/account/context-selections')) {
      const body = JSON.parse(rawBody ?? '{}') as SelectionCall
      selectionCalls.push(body)
      const pickedWorkspace =
        backend.workspaces.find((item) => item.workspace_id === body.workspace_id) ?? null
      const result: ContextSelectionResult = {
        tenant_id: body.tenant_id,
        tenant_name: backend.tenants.find((item) => item.tenant_id === body.tenant_id)?.name ?? null,
        workspace_id: body.workspace_id,
        workspace_name: pickedWorkspace?.name ?? null,
        library_id: body.library_id,
        capabilities: ['asset_manage'],
        permission_version: 1,
        credential_version: 1,
        available: { tenants: backend.tenants, workspaces: backend.workspaces },
      }
      return jsonResponse(200, result)
    }

    if (url.includes('/asset/libraries')) {
      return jsonResponse(200, { items: backend.libraries, next_cursor: null })
    }

    throw new Error(`未预期的请求：${method} ${url}`)
  })
}

// ---------------------------------------------------------------------------
// 挂载
// ---------------------------------------------------------------------------

interface MountOptions {
  tenantId?: string | null
  workspaceId?: string | null
  libraryId?: string | null
  capabilities?: string[]
}

async function mountShell(options: MountOptions = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)

  const session = useSessionStore()
  session.authenticated = true
  session.tenantId = options.tenantId === undefined ? 'tenant-1' : options.tenantId
  session.tenantName = session.tenantId ? '租户一' : null
  session.workspaceId = options.workspaceId ?? null
  session.libraryId = options.libraryId ?? null
  session.capabilities = options.capabilities ?? ['asset_manage']
  // 写凭证存在：切范围是 POST，缺了它 CSRF 层会拦
  session.csrfToken = 'csrf-test'

  const router = createRouter({
    history: createMemoryHistory(),
    // 壳的 `<RouterView>` 渲染这一条（真实应用里是子路由）；不要在这里再挂
    // 一层 WorkspaceShell——`RouterView` 会按 depth 重复渲染同一个布局。
    routes: [{ path: '/', component: { template: '<div>content</div>' } }],
  })
  await router.push('/')
  await router.isReady()

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const wrapper = mount(WorkspaceShell, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
    attachTo: document.body,
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, session }
}

beforeEach(() => {
  selectionCalls = []
  /**
   * jsdom 的 `HTMLDialogElement` 没实现 `close()/showModal()`，而 `Dialog.vue`
   * 在卸载时会调 `close()`。这里是**测试环境的补齐**，不是产品代码的兜底。
   */
  if (typeof HTMLDialogElement !== 'undefined') {
    HTMLDialogElement.prototype.close ??= function close() {}
    HTMLDialogElement.prototype.showModal ??= function showModal() {}
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

// ---------------------------------------------------------------------------

describe('范围面板：三个槽位都在', () => {
  it('渲染出租户 / 工作空间 / 素材库三个可选槽位', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一'), tenant('tenant-2', '租户二')],
      workspaces: [workspace('ws-1', '华东'), workspace('ws-2', '华南')],
      libraries: [library('lib-1', '品牌库'), library('lib-2', '素材库')],
    })

    // 范围不完整（未选工作空间/库）：挂载后会探测一次候选集，下拉才有内容
    const { wrapper } = await mountShell({ workspaceId: null, libraryId: null })

    expect(wrapper.find('[data-testid="scope-slot-tenant"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-slot-workspace"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-slot-library"]').exists()).toBe(true)

    // 有多个候选时才给下拉（单候选给下拉是噪音）
    expect(wrapper.find('[data-testid="scope-select-tenant"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-select-workspace"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-select-library"]').exists()).toBe(true)

    wrapper.unmount()
  })
})

describe('范围面板：渲染期不写会话（AC-05 会真的落库）', () => {
  it('范围完整时挂载一次 AC-05 都不发——「渲染即写」会静默清空用户已选的库', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东'), workspace('ws-2', '华南')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper } = await mountShell({ workspaceId: 'ws-1', libraryId: 'lib-1' })

    /**
     * `AC-05` 会把 body 的三层值写进 Redis 会话，而 body 里
     * `workspace_id: null` 等价于「只选租户」（后端
     * `test_switch_tenant_without_workspace_clears_workspace` 断言过：
     * 同租户只传 tenant 也会清空 workspace/library）。
     * 所以「打开页面」绝不能顺手发一次探测——它可能把已选的库清掉。
     */
    expect(selectionCalls).toEqual([])
    // 当前值照常展示，只是候选集要用户点「切换…」才加载
    expect(wrapper.find('[data-testid="scope-load-workspaces"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('品牌库')

    wrapper.unmount()
  })

  it('用户点「切换…」后的探测携带完整三层当前值（不会用 null 顶替）', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东'), workspace('ws-2', '华南')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper } = await mountShell({ workspaceId: 'ws-1', libraryId: 'lib-1' })

    await wrapper.find('[data-testid="scope-load-workspaces"] button').trigger('click')
    await flushPromises()

    expect(selectionCalls.length).toBe(1)
    expect(selectionCalls[0]).toMatchObject({
      tenant_id: 'tenant-1',
      workspace_id: 'ws-1',
      library_id: 'lib-1',
    })
    // 下拉出现，且探测没有改动会话里的任何一层
    expect(wrapper.find('[data-testid="scope-select-workspace"]').exists()).toBe(true)

    wrapper.unmount()
  })
})

describe('范围面板：点选真的切换', () => {
  it('切换素材库：调 switchScope 且三层选择完整', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东'), workspace('ws-2', '华南')],
      libraries: [library('lib-1', '品牌库'), library('lib-2', '素材库')],
    })

    const { wrapper, session } = await mountShell({
      workspaceId: 'ws-1',
      libraryId: 'lib-1',
    })
    const context = useContextStore()
    const epochBefore = context.epoch

    // 范围已完整：渲染期不发任何 AC-05（见下一条用例），候选取下拉要点「切换…」
    await wrapper.find('[data-testid="scope-load-workspaces"] button').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="scope-select-library"]').setValue('lib-2')
    await flushPromises()

    expect(selectionCalls.at(-1)).toMatchObject({
      tenant_id: 'tenant-1',
      workspace_id: 'ws-1',
      library_id: 'lib-2',
    })
    // 服务端回包已写回会话，且代数递增（旧缓存与旧响应都被作废）
    expect(session.libraryId).toBe('lib-2')
    expect(context.epoch).toBe(epochBefore + 1)

    wrapper.unmount()
  })

  it('切换工作空间：清空库（旧库属于旧工作空间）', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东'), workspace('ws-2', '华南')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper, session } = await mountShell({
      workspaceId: 'ws-1',
      libraryId: 'lib-1',
    })

    await wrapper.find('[data-testid="scope-load-workspaces"] button').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="scope-select-workspace"]').setValue('ws-2')
    await flushPromises()

    // 切工作空间那一次必须把库一起清空（旧库属于旧工作空间，留着只会 404）
    expect(selectionCalls).toContainEqual(
      expect.objectContaining({
        tenant_id: 'tenant-1',
        workspace_id: 'ws-2',
        library_id: null,
      }),
    )
    expect(session.workspaceId).toBe('ws-2')
    // 该租户只有一个库：清空后立刻被自动选回，用户不用再点一次
    expect(selectionCalls.at(-1)).toMatchObject({ workspace_id: 'ws-2', library_id: 'lib-1' })

    wrapper.unmount()
  })
})

describe('范围面板：只有一个候选时自动选中', () => {
  it('登录只签了租户：单工作空间 + 单素材库被自动选中，用户不再卡在「未选中」', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper, session } = await mountShell({
      tenantId: 'tenant-1',
      workspaceId: null,
      libraryId: null,
    })

    // 1) 自动选了工作空间
    expect(selectionCalls).toContainEqual(
      expect.objectContaining({
        tenant_id: 'tenant-1',
        workspace_id: 'ws-1',
        library_id: null,
      }),
    )
    // 2) 工作空间落定后继续自动选库（三步都发完才算修好）
    expect(selectionCalls.at(-1)).toMatchObject({
      tenant_id: 'tenant-1',
      workspace_id: 'ws-1',
      library_id: 'lib-1',
    })
    expect(session.workspaceId).toBe('ws-1')
    expect(session.libraryId).toBe('lib-1')

    // 单候选不渲染无意义的下拉，但仍显示名字
    expect(wrapper.find('[data-testid="scope-select-library"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('品牌库')

    wrapper.unmount()
  })

  it('没有租户时也自动选中唯一的租户（否则永远发不出 AC-05）', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper, session } = await mountShell({
      tenantId: null,
      workspaceId: null,
      libraryId: null,
    })

    expect(selectionCalls[0]?.tenant_id).toBe('tenant-1')
    expect(session.tenantId).toBe('tenant-1')

    wrapper.unmount()
  })

  it('零候选时不自动切换，并给出可执行的说明', async () => {
    stubBackend({ tenants: [tenant('tenant-1', '租户一')], workspaces: [], libraries: [] })

    const { wrapper } = await mountShell({
      tenantId: 'tenant-1',
      workspaceId: null,
      libraryId: null,
    })

    // 只可能是挂载时那次「探」候选集，没有任何自动切换
    expect(selectionCalls.length).toBe(1)
    expect(wrapper.text()).toContain('该租户下没有可用工作空间')

    wrapper.unmount()
  })
})

describe('范围面板：单候选时「切换…」按钮不消失（P0 回归）', () => {
  /**
   * 缺陷原文（真浏览器复现）：点「切换…」→ `AC-05` 返回 200、后端日志写
   * 「会话范围已更新」，但**按钮直接消失**、候选列表不渲染、没有任何提示。
   *
   * 根因是可见性条件用了「候选集加载完成与否」这个中间态：点击后它变真，
   * 而本租户只有 1 个工作空间（下拉要求 `> 1`），于是下拉不渲染、按钮条件也
   * 不成立——整行只剩文案。判据改成**实际候选数量**后三条都在：
   *   1. 按钮始终在（单值场景改为禁用 + 说明原因）
   *   2. 点击后有可见反馈（从可点变成禁用 + 「无需切换」）
   *   3. 多值场景仍走原来的下拉（见上一个 describe）
   */
  it('单工作空间：点完按钮还在，且禁用并写明「无需切换」', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper } = await mountShell({ workspaceId: 'ws-1', libraryId: 'lib-1' })
    const button = () => wrapper.find('[data-testid="scope-load-workspaces"]')

    expect(button().exists()).toBe(true)
    expect(button().find('button').attributes('disabled')).toBeUndefined()

    await button().find('button').trigger('click')
    await flushPromises()

    // 1) 按钮没消失（这是本条回归守卫的核心）
    expect(button().exists()).toBe(true)
    // 2) 单候选下不再假装能切：禁用 + 原因（title/aria/可见小字三通道）
    const inner = button().find('button')
    expect(inner.attributes('disabled')).toBeDefined()
    expect(inner.attributes('title')).toContain('当前仅 1 个工作空间')
    expect(inner.attributes('aria-describedby')).toBeTruthy()
    expect(wrapper.text()).toContain('当前仅 1 个工作空间，无需切换')
    // 3) 单候选不该冒出无意义的下拉
    expect(wrapper.find('[data-testid="scope-select-workspace"]').exists()).toBe(false)

    wrapper.unmount()
  })

  it('多工作空间：点完仍渲染下拉（原交互不变），按钮让位给下拉', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东'), workspace('ws-2', '华南')],
      libraries: [library('lib-1', '品牌库')],
    })

    const { wrapper } = await mountShell({ workspaceId: 'ws-1', libraryId: 'lib-1' })

    expect(wrapper.find('[data-testid="scope-select-workspace"]').exists()).toBe(false)
    await wrapper.find('[data-testid="scope-load-workspaces"] button').trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="scope-select-workspace"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="scope-load-workspaces"]').exists()).toBe(false)

    wrapper.unmount()
  })
})

describe('素材库页：点选库 = 切范围', () => {
  it('点另一个库会发出 AC-05 并把 library_id 写回会话', async () => {
    stubBackend({
      tenants: [tenant('tenant-1', '租户一')],
      workspaces: [workspace('ws-1', '华东')],
      libraries: [library('lib-1', '品牌库'), library('lib-2', '素材库')],
    })

    const pinia = createPinia()
    setActivePinia(pinia)
    const session = useSessionStore()
    session.authenticated = true
    session.tenantId = 'tenant-1'
    session.workspaceId = 'ws-1'
    session.libraryId = 'lib-1'
    session.capabilities = ['asset_manage']
    session.csrfToken = 'csrf-test'

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/libraries', component: LibrariesPage }],
    })
    await router.push('/libraries')
    await router.isReady()

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    })
    // 经 `<router-view>` 渲染：`onBeforeRouteLeave` 只在真实路由记录下生效
    const wrapper = mount(
      { template: '<router-view />' },
      { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] } },
    )
    await flushPromises()

    const items = wrapper.findAll('.libs__item')
    expect(items.length).toBe(2)
    await items[1]!.trigger('click')
    await flushPromises()

    // 只打开编辑表单是不够的：必须真的切范围，否则 /assets 仍是「未选中」
    expect(selectionCalls.at(-1)).toMatchObject({
      tenant_id: 'tenant-1',
      workspace_id: 'ws-1',
      library_id: 'lib-2',
    })
    expect(session.libraryId).toBe('lib-2')

    wrapper.unmount()
  })
})
