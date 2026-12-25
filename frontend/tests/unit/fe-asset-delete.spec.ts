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
import type { AssetView, AvatarView, Page } from '@/shared/api/types'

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
    revision: '7',
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

function makeAvatar(overrides: Partial<AvatarView> = {}): AvatarView {
  return {
    avatar_id: 'avt-1',
    library_id: 'lib-1',
    business_node_id: 'node-proj',
    avatar_name: '口播小美',
    params: { avatar_short: '美', voice: '自然女声', speed: '1.0x', template: '品牌种草 / 产品测评' },
    params_schema_version: 'v1',
    params_hash: 'h'.repeat(64),
    auth_expire: '2028-01-01T02:00:00Z',
    channels: ['抖音'],
    copyright: null,
    status: 'active',
    rights_status: 'cleared',
    license_evidence_object_id: null,
    revision: '5',
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock
const patchMock = api.patch as unknown as Mock

function primeApi(options: { assets: AssetView[]; recycle: AssetView[]; avatars?: AvatarView[] }): void {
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
    if (path === '/api/v1/asset/avatars') {
      return { items: options.avatars ?? [], next_cursor: null }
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
          revision: '1',
          tree_revision: '7',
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
    expect(body.expected_revision).toBe('7')
    // soft 不是危险动作：不能顺手带上 purge 的显式确认
    expect(body.confirm).toBe(false)
    expect(typeof body.command_id).toBe('string')

    wrapper.unmount()
  })
})

describe('彻底删除（purge）', () => {
  it('回收站里确认后发 mode=purge + confirm=true，且弹层写明「无法恢复」', async () => {
    const deleted = makeAsset({ asset_id: 'asset-9', status: 'deleted', revision: '4' })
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
    expect(body.expected_revision).toBe('4')

    wrapper.unmount()
  })

  it('彻底删除后那条从回收站消失（refetch 拿到空列表 → 弹窗空态）', async () => {
    // 后端已定稿：purge 会把素材主档标成 `deleting`，AS-14 回收站查询不再列出它
    const recycle: AssetView[] = [makeAsset({ asset_id: 'asset-9', status: 'deleted', revision: '4' })]
    primeApi({ assets: [], recycle })
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/assets/asset-9/deletion-requests') {
        recycle.length = 0
        // `AS-13` 真实响应 `AssetDeletedView`：四字段，purge → `status: 'cleanup_requested'`
        return {
          asset_id: 'asset-9',
          status: 'cleanup_requested',
          accepted: true,
          note: '已标记彻底删除；对象清理由运维 GC 按保留期执行',
        }
      }
      throw new Error(`unexpected POST ${path}`)
    })
    const wrapper = await mountAssetsPage()

    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()
    expect(findButton(wrapper, '彻底删除').exists()).toBe(true)

    await findButton(wrapper, '彻底删除').trigger('click')
    await flushPromises()
    await findButton(wrapper, '确认彻底删除').trigger('click')
    await flushPromises()
    await flushPromises()

    // 已标清理的那条不再出现在回收站里，弹窗回到空态
    expect(wrapper.text()).toContain('回收站为空')
    expect(
      wrapper.findAll('button').filter((node) => node.text().trim() === '彻底删除').length,
    ).toBe(0)
    // 提示如实说明已提交彻底删除（不谎称「立刻物理删除」）
    expect(wrapper.text()).toContain('已提交彻底删除')

    wrapper.unmount()
  })
})

describe('从回收站恢复（restore）', () => {
  it('确认后发 mode=restore + expected_revision，且不带 confirm（不是危险动作）', async () => {
    const deleted = makeAsset({ asset_id: 'asset-7', status: 'deleted', revision: '5' })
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
    expect(body.expected_revision).toBe('5')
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
    const deleted = makeAsset({ asset_id: 'asset-8', status: 'deleted', revision: '2' })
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
    // 追踪编号不上屏（内部标识），只留在 title 供排查
    expect(wrapper.text()).not.toContain('trace-restore')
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
    // 追踪编号不上屏（内部标识）
    expect(text).not.toContain('trace-409')
    // 弹层不关闭：用户要能读到原因再决定（这里没有「重试自动成功」的假象）
    expect(findButton(wrapper, '确认移入回收站').exists()).toBe(true)

    wrapper.unmount()
  })
})

describe('项目标签可写（AS-10 PATCH）', () => {
  it('保存时 body 带上 project_tags，且 If-Match 用的是当前 revision', async () => {
    primeApi({ assets: [makeAsset({ project_tags: ['双十一'] })], recycle: [] })
    patchMock.mockResolvedValue(makeAsset({ project_tags: ['双十一', '新品'], revision: '8' }))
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

/**
 * 回收站是**弹窗**（原型 `renderRecycleModalHTML`，`SparkRise(2).html:1439-1446`）。
 *
 * 此前是页内落到底部的一个 `section`，用户说「原型里点回收站是弹出来的」——
 * 页面底部多出一整块内嵌区块，与原型行为不一致。
 */
describe('回收站以弹窗形式打开（AS-14）', () => {
  it('点「回收站 (n)」之前不渲染，点了才出现弹窗', async () => {
    const deleted = makeAsset({ asset_id: 'asset-9', status: 'deleted', revision: '4' })
    primeApi({ assets: [], recycle: [deleted] })
    const wrapper = await mountAssetsPage()

    // 未打开：页面上没有回收站列表（不是内嵌 section 了）
    expect(wrapper.find('.recycle-list').exists()).toBe(false)

    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()

    const dialog = wrapper.find('dialog')
    expect(dialog.exists(), '回收站应以弹窗打开').toBe(true)
    expect(dialog.text()).toContain('素材回收站（保留 30 天）')
    expect(dialog.text()).toContain('误删素材可一键恢复至原项目，超过 30 天自动清理。')
    expect(wrapper.find('.recycle-list').exists()).toBe(true)
    // 关闭按钮在弹窗底部（原型同款「关闭」）
    expect(dialog.text()).toContain('关闭')

    wrapper.unmount()
  })

  it('回收站为空时说清「暂存 30 天」，不留白', async () => {
    primeApi({ assets: [], recycle: [] })
    const wrapper = await mountAssetsPage()

    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()

    const dialog = wrapper.find('dialog')
    expect(dialog.text()).toContain('回收站为空')
    expect(dialog.text()).toContain('删除的素材会在这里暂存 30 天')
    expect(wrapper.find('.recycle-list').exists()).toBe(false)

    wrapper.unmount()
  })
})

/**
 * 「+ 新建数字人」必须是能点的（原型 `data-action="addDigital"` →
 * `renderDigitalModalHTML`）。此前按钮 `disabled`，用户点了没反应。
 */
describe('新建数字人（AS-19 POST /avatars）', () => {
  it('点开后弹窗有名称/到期时间，保存发出契约字段', async () => {
    primeApi({ assets: [], recycle: [] })
    postMock.mockResolvedValue({ avatar_id: 'avt-1', avatar_name: '小美' })
    const wrapper = await mountAssetsPage()

    const openButton = wrapper.find('[data-testid="avatar-open-create"]')
    expect(openButton.exists()).toBe(true)
    expect(openButton.attributes('disabled')).toBeUndefined()
    await openButton.trigger('click')
    await flushPromises()

    const dialog = wrapper.find('dialog')
    expect(dialog.text()).toContain('新建品牌数字人')
    // 原型的五组字段都在
    expect(wrapper.find('#dg-name').exists()).toBe(true)
    expect(wrapper.find('#dg-voice').exists()).toBe(true)
    expect(wrapper.find('#dg-speed').exists()).toBe(true)
    expect(wrapper.find('#dg-template').exists()).toBe(true)
    expect(wrapper.find('#dg-expire').exists()).toBe(true)

    await wrapper.find('#dg-name').setValue('口播小美')
    await wrapper.find('#dg-voice').setValue('沉稳男声')
    await wrapper.find('#dg-speed').setValue('1.1x')
    await wrapper.find('#dg-expire').setValue('2028-01-01T10:00')
    await flushPromises()

    await findButton(wrapper, '保存数字人').trigger('click')
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { query: Record<string, unknown>; idempotencyKey: unknown },
    ]
    expect(path).toBe('/api/v1/asset/avatars')
    expect(options.query.library_id).toBe('lib-1')
    expect(body.business_node_id).toBe('node-proj')
    expect(body.avatar_name).toBe('口播小美')
    expect(body.params).toMatchObject({ voice: '沉稳男声', speed: '1.1x' })
    // auth_expire 必填且必须带时区（后端拒 naive 时间）
    expect(String(body.auth_expire).endsWith('Z')).toBe(true)
    expect(typeof body.command_id).toBe('string')

    wrapper.unmount()
  })

  it('没填到期时间就不发请求：说清原因（不能静默失败）', async () => {
    primeApi({ assets: [], recycle: [] })
    const wrapper = await mountAssetsPage()

    await wrapper.find('[data-testid="avatar-open-create"]').trigger('click')
    await flushPromises()
    await wrapper.find('#dg-name').setValue('口播小美')
    await findButton(wrapper, '保存数字人').trigger('click')
    await flushPromises()

    expect(postMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('必须填写肖像授权到期时间')
    wrapper.unmount()
  })
})

/**
 * 清空回收站（原型 `emptyRecycle`，`SparkRise(2).html:1439-1446 / 1967`）。
 *
 * 一次清空是不可逆动作：必须先二次确认；结果（清了几条、跳过几条）如实显示，
 * 失败时给出服务端原因，不能静默。
 */
describe('清空回收站（POST /recycle-bin/clear-requests）', () => {
  async function openRecycle(wrapper: ReturnType<typeof mount>) {
    await findRecycleButton(wrapper).trigger('click')
    await flushPromises()
    await flushPromises()
  }

  it('非空时出现按钮：点→就地确认→发 confirm=true + command_id，结果显示 processed 且列表清空', async () => {
    // 后端已定稿：清空后 `GET /recycle-bin` 不再返回已标清理的行（AS-14 排除
    // `status='deleting'`），所以这里用可变数组模拟「清空后列表真的空了」
    const recycle: AssetView[] = [makeAsset({ asset_id: 'asset-9', status: 'deleted', revision: '4' })]
    primeApi({ assets: [], recycle })
    postMock.mockImplementation(async (path: string) => {
      if (path === '/api/v1/asset/recycle-bin/clear-requests') {
        recycle.length = 0
        // `RecycleClearedView` 真实响应：`status` 恒为 `'cleared'`（不是 'completed'）
        return { status: 'cleared', processed: 1, skipped: [], cleanup_objects: 2, note: '已清空回收站' }
      }
      throw new Error(`unexpected POST ${path}`)
    })
    const wrapper = await mountAssetsPage()
    await openRecycle(wrapper)

    const clearButton = findButton(wrapper, '清空回收站')
    await clearButton.trigger('click')
    await flushPromises()
    // 二次确认：还没发请求，且说清「无法恢复」
    expect(postMock).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('彻底删除，无法恢复')

    const beforeRefetch = getMock.mock.calls.length
    await findButton(wrapper, '确认清空回收站').trigger('click')
    await flushPromises()
    await flushPromises()

    expect(postMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { query: Record<string, unknown>; idempotencyKey: unknown },
    ]
    expect(path).toBe('/api/v1/asset/recycle-bin/clear-requests')
    expect(body.confirm).toBe(true)
    expect(typeof body.command_id).toBe('string')
    expect(options.idempotencyKey).toBe(body.command_id)
    expect(options.query.library_id).toBe('lib-1')

    // 结果如实显示：processed 的条数 + 服务端 note
    expect(wrapper.text()).toContain('已清空 1 条')
    expect(wrapper.text()).toContain('已清空回收站')

    // 清空后要刷新回收站 / 主列表 / 统计目录
    const refetched = getMock.mock.calls.slice(beforeRefetch).map((call) => call[0] as string)
    expect(refetched).toContain('/api/v1/asset/recycle-bin')
    expect(refetched).toContain('/api/v1/asset/assets')

    // 刷新后回收站真的空了：弹窗回到空态，底部「清空回收站」按钮不再出现
    expect(wrapper.text()).toContain('回收站为空')
    expect(
      wrapper.findAll('button').filter((node) => node.text().trim() === '清空回收站').length,
      '回收站空了就不该再显示「清空回收站」',
    ).toBe(0)

    wrapper.unmount()
  })

  it('被活跃引用跳过时说明跳过数量，不只报成功', async () => {
    const kept = makeAsset({ asset_id: 'asset-10', status: 'deleted', revision: '3' })
    primeApi({ assets: [], recycle: [kept] })
    postMock.mockResolvedValue({
      status: 'cleared',
      processed: 1,
      // 后端只给稳定字符串 reason='active_reference'，条数取数组长度
      skipped: [{ asset_id: 'asset-10', reason: 'active_reference' }],
      cleanup_objects: 1,
      note: '',
    })
    const wrapper = await mountAssetsPage()
    await openRecycle(wrapper)

    await findButton(wrapper, '清空回收站').trigger('click')
    await flushPromises()
    await findButton(wrapper, '确认清空回收站').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已清空 1 条')
    expect(wrapper.text()).toContain('1 条因仍被活跃引用被跳过')
    wrapper.unmount()
  })

  it('失败时显示服务端 message 与人话原因，不静默', async () => {
    const deleted = makeAsset({ asset_id: 'asset-9', status: 'deleted', revision: '4' })
    primeApi({ assets: [], recycle: [deleted] })
    postMock.mockRejectedValue(
      new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '回收站里仍有素材被活跃引用，本次未清空',
        traceId: 'trace-clear',
      }),
    )
    const wrapper = await mountAssetsPage()
    await openRecycle(wrapper)

    await findButton(wrapper, '清空回收站').trigger('click')
    await flushPromises()
    await findButton(wrapper, '确认清空回收站').trigger('click')
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('回收站里仍有素材被活跃引用，本次未清空')
    // 人话原因来自 errorCodeLabel('E0005')；追踪编号不上屏
    expect(text).toContain('当前状态不允许这个操作')
    expect(text).not.toContain('trace-clear')
    wrapper.unmount()
  })

  it('回收站为空时不显示「清空回收站」按钮', async () => {
    primeApi({ assets: [], recycle: [] })
    const wrapper = await mountAssetsPage()
    await openRecycle(wrapper)

    expect(wrapper.text()).toContain('回收站为空')
    const clearButtons = wrapper.findAll('button').filter((node) => node.text().trim() === '清空回收站')
    expect(clearButtons.length).toBe(0)
    wrapper.unmount()
  })
})

/**
 * 卡片「配置」不再是禁用占位（原型 `data-action="editDigital"` →
 * `renderDigitalModalHTML(aid)`）：复用新建弹窗做「新建 / 配置」双模式，
 * 保存走 `PATCH /avatars`（`If-Match` 必带，CAS 冲突由后端 409 兜底）。
 */
describe('配置数字人（AS-19 PATCH /avatars）', () => {
  it('点「配置」→ 预填当前值 → 保存发 PATCH：params 合并保留旧键，If-Match 用当前 revision', async () => {
    const avatar = makeAvatar({
      params: {
        avatar_short: '美',
        // 不在默认下拉里的旧值：必须原样保留并显示，不能悄悄改成默认音色
        voice: '温柔男声',
        speed: '1.2x',
        template: '品牌种草 / 产品测评',
        custom_key: '原样保留',
      },
    })
    primeApi({ assets: [], recycle: [], avatars: [avatar] })
    patchMock.mockResolvedValue({ ...avatar, revision: '6', avatar_name: '口播小美 2' })
    const wrapper = await mountAssetsPage()

    // 卡片上显示音色 / 语速 / 模板（原型同款）
    expect(wrapper.text()).toContain('音色：温柔男声 · 语速：1.2x')

    const configButton = wrapper.findAll('button').filter((node) => node.text().trim() === '配置')[0]
    expect(configButton, '每张数字人卡片要有「配置」按钮').toBeTruthy()
    expect(configButton!.attributes('disabled')).toBeUndefined()
    await configButton!.trigger('click')
    await flushPromises()

    const dialog = wrapper.find('dialog')
    expect(dialog.text()).toContain('配置数字人 · 口播小美')
    // 预填：名称 / 音色（旧值也在下拉里）/ 语速 / 到期时间
    expect((wrapper.find('#dg-name').element as HTMLInputElement).value).toBe('口播小美')
    expect((wrapper.find('#dg-voice').element as HTMLSelectElement).value).toBe('温柔男声')
    expect((wrapper.find('#dg-speed').element as HTMLSelectElement).value).toBe('1.2x')
    expect((wrapper.find('#dg-expire').element as HTMLInputElement).value).not.toBe('')

    await wrapper.find('#dg-name').setValue('口播小美 2')
    await wrapper.find('#dg-voice').setValue('沉稳男声')
    await flushPromises()

    await findButton(wrapper, '保存数字人').trigger('click')
    await flushPromises()

    expect(postMock).not.toHaveBeenCalled()
    expect(patchMock).toHaveBeenCalledTimes(1)
    const [path, body, options] = patchMock.mock.calls[0] as [
      string,
      Record<string, unknown>,
      { headers: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/asset/avatars')
    expect(body.avatar_id).toBe('avt-1')
    expect(body.avatar_name).toBe('口播小美 2')
    // params 是「合并后覆盖」：本页不认识的旧键不能被丢掉
    expect(body.params).toMatchObject({
      avatar_short: '美',
      voice: '沉稳男声',
      speed: '1.2x',
      template: '品牌种草 / 产品测评',
      custom_key: '原样保留',
    })
    expect(String(body.auth_expire).endsWith('Z')).toBe(true)
    expect(options.headers['If-Match']).toBe('5')

    // 成功后关闭弹窗并给出提示
    expect(wrapper.text()).toContain('已更新数字人「口播小美 2」配置')
    wrapper.unmount()
  })
})
