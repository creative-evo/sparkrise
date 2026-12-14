/**
 * `AS-13` 删除 / 彻底删除的请求契约（原型映射审计里 deleteAsset / purgeAsset 两条 ❌）。
 *
 * 三件事只要错一件，后果都不是「体验差」而是**数据事故**：
 *
 * 1. `soft` 必须带 `expected_revision`——不带就是「闭着眼睛删」，
 *    别人刚改过的素材会被按旧快照删掉；
 * 2. `purge` 必须带 `confirm: true`——后端 422 兜底，但前端**主动**带，
 *    不能让「物理清理」变成一个参数漏发就能执行的动作；
 * 3. 409（仍被活跃引用）不能被渲染成通用失败：服务端 message 是唯一解释
 *    「为什么删不掉」的信息，`E0005` 的人话由 `errorCodeLabel` 给。
 * 4. 「恢复」必须带 `expected_revision` 且**不**带 `confirm`——它是把素材放回
 *    在用列表的动作，与 purge 不是同一档风险（后端 `UE-asset-04` 提供
 *    `mode=restore`；此前回收站里只有「彻底删除」，因为后端没有恢复接口）。
 *
 * 这里断言的是**发出去的 body** 与**弹层里给用户看的字**，不是「点了没崩」。
 */

import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import { ApiError } from '@/shared/api/errors'
import type { AssetView, Page } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

const SHA = 'a'.repeat(64)

/**
 * jsdom 没有实现 `<dialog>` 的 `showModal`：补一个可观测的桩。
 * 没有它，弹层内容虽然渲染在 DOM 里，`showModal()` 会直接抛 TypeError 把用例带红。
 */
beforeAll(() => {
  const proto = window.HTMLDialogElement.prototype
  proto.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close = function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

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
    revision: 7,
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock

function primeApi(options: { assets: AssetView[]; recycle: AssetView[] }): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/assets') {
      return { items: options.assets, next_cursor: null } satisfies Page<AssetView>
    }
    if (path === '/api/v1/asset/recycle-bin') {
      return { items: options.recycle, next_cursor: null } satisfies Page<AssetView>
    }
    if (path === '/api/v1/asset/categories') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      // 恢复（AS-13）必须挂到一个 project 节点上：这条链路自 `BUG-002` 之后
      // 只接受 `node_type_code === 'project'` 的节点，品牌/库根不算
      return {
        items: [
          { node_id: 'node-root', library_id: 'lib-1', parent_node_id: null, node_type_code: 'library_root', display_name: null },
          { node_id: 'node-brand', library_id: 'lib-1', parent_node_id: 'node-root', node_type_code: 'brand', display_name: '星野咖啡' },
          { node_id: 'node-proj', library_id: 'lib-1', parent_node_id: 'node-brand', node_type_code: 'project', display_name: '春季上新' },
        ].map((node, index) => ({
          profile_kind: null,
          attributes: {},
          sort_order: index,
          revision: 1,
          tree_revision: 7,
          ...node,
        })),
        next_cursor: null,
      }
    }
    if (path.endsWith('/versions')) {
      return { items: [], next_cursor: null }
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return options.assets[0] ?? makeAsset()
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
  // 写接口需要 CSRF 明文（后端只在登录/改密时下发）：测试里给一个非空值，
  // 否则 `writeCredentialsMissing` 恒真，所有保存按钮都按设计禁用
  session.csrfToken = 'csrf-test'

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

/** 按可见文案找按钮：断言的是「用户点的是哪个」，不是 DOM 里的第几个。 */
function findButton(wrapper: ReturnType<typeof mount>, text: string) {
  const matches = wrapper.findAll('button').filter((node) => node.text().trim() === text)
  if (matches.length === 0) {
    throw new Error(`没有找到文案为「${text}」的按钮；现有按钮：${wrapper.findAll('button').map((n) => n.text().trim()).join(' | ')}`)
  }
  return matches[0]!
}

/**
 * 回收站按钮的文案**随真实条数变**（台账 `UE-verify-03`：折叠时不再恒为 `(0)`），
 * 所以按前缀找、再单独断言括号里的数字，而不是把 `(0)` 写死进选择器。
 */
function findRecycleButton(wrapper: ReturnType<typeof mount>) {
  const matches = wrapper.findAll('button').filter((node) => node.text().trim().startsWith('回收站 ('))
  if (matches.length === 0) {
    throw new Error(`没有找到「回收站 (n)」按钮；现有按钮：${wrapper.findAll('button').map((n) => n.text().trim()).join(' | ')}`)
  }
  return matches[0]!
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  patchMock.mockReset()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
})

describe('移入回收站（soft）', () => {
  it('确认后发的 body 带 mode=soft、expected_revision，且不带 confirm', async () => {
    primeApi({ assets: [makeAsset()], recycle: [] })
    const wrapper = await mountAssetsPage()

    await findButton(wrapper, '移入回收站').trigger('click')
    await flushPromises()

    // 二次确认：弹层里说明「移入回收站」，此时还没发请求
    expect(wrapper.text()).toContain('将移入回收站')
    expect(postMock).not.toHaveBeenCalled()

    await findButton(wrapper, '确认移入回收站').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/asset/assets/asset-1/deletion-requests')
    expect(body.mode).toBe('soft')
    expect(body.expected_revision).toBe(7)
    // soft 不是危险动作：不能顺手带上 purge 的显式确认
    expect(body.confirm).toBe(false)
    expect(typeof body.command_id).toBe('string')

    wrapper.unmount()
  })
})

describe('彻底删除（purge）', () => {
  it('回收站里确认后发 mode=purge + confirm=true，且弹层写明「无法恢复」', async () => {
    const deleted = makeAsset({ asset_id: 'asset-9', status: 'deleted', revision: 4 })
    primeApi({ assets: [], recycle: [deleted] })
    const wrapper = await mountAssetsPage()

    // 折叠状态就显示真实条数（台账 `UE-verify-03`：此前恒为 (0)，展开才有数）
    expect(findRecycleButton(wrapper).text().trim()).toBe('回收站 (1)')

    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()

    // 回收站里现在有「恢复」按钮（后端已提供 mode=restore）
    expect(findButton(wrapper, '恢复').exists()).toBe(true)
    // 不再宣称「暂不支持恢复」——接口有了，留那句话就是新的谎话
    expect(wrapper.text()).not.toContain('暂不支持恢复到项目')

    await findButton(wrapper, '彻底删除').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('彻底删除，无法恢复')

    await findButton(wrapper, '确认彻底删除').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/asset/assets/asset-9/deletion-requests')
    expect(body.mode).toBe('purge')
    // purge 的前置条件：显式 confirm=true（后端 422 兜底，但不靠它兜底）
    expect(body.confirm).toBe(true)
    expect(body.expected_revision).toBe(4)

    wrapper.unmount()
  })
})

describe('从回收站恢复（restore）', () => {
  it('确认后发 mode=restore + expected_revision，且不带 confirm（不是危险动作）', async () => {
    const deleted = makeAsset({ asset_id: 'asset-7', status: 'deleted', revision: 5 })
    primeApi({ assets: [], recycle: [deleted] })
    const wrapper = await mountAssetsPage()

    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()

    await findButton(wrapper, '恢复').trigger('click')
    await flushPromises()
    // 二次确认：说明「回到列表、状态重置」，此时还没发请求
    expect(wrapper.text()).toContain('从回收站恢复')
    expect(postMock).not.toHaveBeenCalled()

    await findButton(wrapper, '确认恢复').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body] = postMock.mock.calls[0] as [string, Record<string, unknown>]
    expect(path).toBe('/api/v1/asset/assets/asset-7/deletion-requests')
    expect(body.mode).toBe('restore')
    expect(body.expected_revision).toBe(5)
    // 恢复要落到一个项目节点上（后端 AS-13 必填且校验同库 project）
    expect(body.business_node_id).toBe('node-proj')
    // 恢复不是危险动作：不能顺手带上 purge 的显式确认
    expect(body.confirm).toBe(false)
    expect(typeof body.command_id).toBe('string')

    // 恢复成功后要刷新回收站与主列表（素材要回到列表里）
    const paths = getMock.mock.calls.map((call) => call[0] as string)
    expect(paths.filter((p) => p === '/api/v1/asset/recycle-bin').length).toBeGreaterThan(1)
    expect(paths.filter((p) => p === '/api/v1/asset/assets').length).toBeGreaterThan(1)

    wrapper.unmount()
  })

  it('恢复失败（409 同内容重复）原样显示服务端原因', async () => {
    const deleted = makeAsset({ asset_id: 'asset-8', status: 'deleted', revision: 2 })
    primeApi({ assets: [], recycle: [deleted] })
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '同节点已有相同内容的素材，恢复会重复，请先处理那条记录',
        traceId: 'trace-restore',
      }),
    )
    const wrapper = await mountAssetsPage()

    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()
    await findButton(wrapper, '恢复').trigger('click')
    await flushPromises()
    await findButton(wrapper, '确认恢复').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('同节点已有相同内容的素材')
    expect(wrapper.text()).toContain('trace-restore')
    // 弹层不关闭：用户要能读到原因
    expect(findButton(wrapper, '确认恢复').exists()).toBe(true)

    wrapper.unmount()
  })
})

describe('删除失败：409 仍被活跃引用', () => {  it('原样显示服务端 message，并给出人话原因（不是通用失败）', async () => {
    primeApi({ assets: [makeAsset()], recycle: [] })
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '素材仍被活跃引用，不能删除',
        traceId: 'trace-409',
        data: { reason: 'HIER_ACTIVE_REFERENCE' },
      }),
    )
    const wrapper = await mountAssetsPage()

    await findButton(wrapper, '移入回收站').trigger('click')
    await flushPromises()
    await findButton(wrapper, '确认移入回收站').trigger('click')
    await flushPromises()

    const text = wrapper.text()
    // 服务端 message 原样保留（它是唯一说得清「为什么删不掉」的信息）
    expect(text).toContain('素材仍被活跃引用，不能删除')
    // 人类可读的原因来自 errorCodeLabel('E0005')，而不是再贴一次原始码
    expect(text).toContain('失败原因：当前状态不允许这个操作')
    // 诚实展示追踪编号，便于排查
    expect(text).toContain('trace-409')
    // 弹层不关闭：用户要能读到原因再决定（这里没有「重试自动成功」的假象）
    expect(findButton(wrapper, '确认移入回收站').exists()).toBe(true)

    wrapper.unmount()
  })
})

describe('项目标签可写（AS-10 PATCH）', () => {
  it('保存时 body 带上 project_tags，且 If-Match 用的是当前 revision', async () => {
    primeApi({ assets: [makeAsset({ project_tags: ['双十一'] })], recycle: [] })
    patchMock.mockResolvedValue(makeAsset({ project_tags: ['双十一', '新品'], revision: 8 }))
    const wrapper = await mountAssetsPage()

    // 选中素材 → 右侧面板出现元数据表单
    await wrapper.find('.asset').trigger('click')
    // 详情查询要落到 `props.asset` 之后基线才稳定（否则晚到的详情会重置表单）
    await flushPromises()
    await flushPromises()

    const custom = wrapper.find('input[aria-label="自定义项目标签"]')
    expect(custom.exists()).toBe(true)
    await custom.setValue('新品')
    await custom.trigger('keydown.enter')
    await flushPromises()

    await findButton(wrapper, '保存元数据').trigger('click')
    await flushPromises()

    expect(patchMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = patchMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { headers: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/asset/assets/asset-1')
    // 前端按最终契约发送（后端 DTO 白名单放开后即生效，见台账 UE-asset-02）
    expect(body.project_tags).toEqual(['双十一', '新品'])
    expect(options.headers['If-Match']).toBe('7')

    wrapper.unmount()
  })
})
