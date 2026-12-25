/**
 * `AS-13` restore 的「归属项目」守卫。
 *
 * 后端正在给 restore 加「必填 `business_node_id` + 校验同库 project」，而
 * `AssetDeletionRequest` 是 `extra="forbid"`：前端不传就直接 400，
 * 原本能用的恢复功能会被改坏。这里钉住四件事：
 *
 * 1. 恢复必须有归属项目：未选 → 按钮 disabled + 说原因，**零请求**；
 * 2. 选中后 `business_node_id` 就是那个项目节点；
 * 3. `soft` / `purge` **不带** 这个字段（后端会忽略，但别制造噪音，也是回归守卫）；
 * 4. 两类可预期失败给不同人话：400「请选择恢复后归属的项目」、409「同内容素材」。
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
import type { AssetView, BusinessNodeView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

const ROOT = 'nod_root'
const BRAND = 'nod_brand'
const PROJECT_A = 'nod_project_a'
const PROJECT_B = 'nod_project_b'

function nodeFixture(): BusinessNodeView[] {
  return [
    { node_id: ROOT, parent_node_id: null, node_type_code: 'library_root', display_name: null },
    { node_id: BRAND, parent_node_id: ROOT, node_type_code: 'brand', display_name: '星野咖啡' },
    { node_id: PROJECT_A, parent_node_id: BRAND, node_type_code: 'project', display_name: '春季上新' },
    { node_id: PROJECT_B, parent_node_id: BRAND, node_type_code: 'project', display_name: '夏季上新' },
  ].map((node, index) => ({
    library_id: 'lib-1',
    profile_kind: null,
    attributes: {},
    sort_order: index,
    revision: '1',
    tree_revision: '7',
    ...node,
  })) as BusinessNodeView[]
}

let nodesFixture: BusinessNodeView[] = nodeFixture()

function assetView(overrides: Partial<AssetView> = {}): AssetView {
  return {
    asset_id: 'ast_deleted',
    library_id: 'lib-1',
    business_node_id: PROJECT_A,
    category_id: null,
    asset_type: 'image',
    file_key: 'assets/lib-1/deleted.png',
    sha256_hex: 'e'.repeat(64),
    size_bytes: 8,
    duration_sec: 0,
    status: 'ready',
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
    current_version_id: null,
    revision: '4',
    created_at: '2026-12-13T00:00:00Z',
    updated_at: '2026-12-13T00:00:00Z',
    ...overrides,
  }
}

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

function primeApi(options: { deletionError?: ApiError } = {}): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodesFixture, next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      return { items: [assetView()], next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      return { items: [], next_cursor: null }
    }
    if (path === '/api/v1/asset/recycle-bin') {
      return { items: [assetView()], next_cursor: null }
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return assetView()
    }
    throw new Error(`unexpected path ${path}`)
  })

  postMock.mockImplementation(async (path: string) => {
    if (options.deletionError && path.endsWith('/deletion-requests')) {
      throw options.deletionError
    }
    if (path.endsWith('/deletion-requests')) {
      return { asset_id: 'ast_deleted', mode: 'restore', note: '已恢复', revision: '5' }
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountAssetsPage(query: Record<string, string> = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['asset_manage']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/assets', component: { template: '<div />' } }],
  })
  await router.push({ path: '/assets', query })
  await router.isReady()

  const wrapper = mount(AssetsPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

function findButton(wrapper: ReturnType<typeof mount>, text: string) {
  const button = wrapper.findAll('button').find((candidate) => candidate.text() === text)
  expect(button, `应有「${text}」按钮`).toBeTruthy()
  return button!
}

/** 打开回收站并点第一条的「恢复」，把恢复弹窗拉出来。 */
async function openRestoreDialog(wrapper: ReturnType<typeof mount>): Promise<void> {
  await findButton(wrapper, '回收站 (1)').trigger('click')
  await flushPromises()
  const list = wrapper.find('.recycle-list')
  expect(list.exists(), '回收站应列出素材').toBe(true)
  await list.find('button').trigger('click') // 该行第一个按钮就是「恢复」
  await flushPromises()
}

const confirmRestoreButton = (wrapper: ReturnType<typeof mount>) =>
  wrapper.findAll('button').find((candidate) => candidate.text() === '确认恢复')!

/** 恢复请求体（`AS-13`）。 */
function deletionBody(): Record<string, unknown> {
  const call = postMock.mock.calls.find((item) => String(item[0]).endsWith('/deletion-requests'))
  expect(call, '应发出删除/恢复请求').toBeTruthy()
  return call?.[1] as Record<string, unknown>
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  nodesFixture = nodeFixture()
  vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  // jsdom 没有实现 <dialog>：`showModal` 会抛 Not implemented
  const proto = window.HTMLDialogElement?.prototype
  if (proto) {
    proto.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '')
    }
    proto.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open')
    }
  }
})

describe('恢复素材必须选归属项目（AS-13）', () => {
  it('未选项目（库里有多个项目）→ 「确认恢复」disabled + 说原因，且零请求', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await openRestoreDialog(wrapper)

    const select = wrapper.find('#restore-target-node')
    expect(select.exists(), '恢复弹窗应有「归属项目」选择器').toBe(true)
    expect((select.element as HTMLSelectElement).value).toBe('')

    const confirm = confirmRestoreButton(wrapper)
    expect(confirm.attributes('disabled')).toBeDefined()
    // 原因必须说清下一步
    expect(confirm.attributes('title')).toContain('请先选择恢复后归属的项目')

    await confirm.trigger('click')
    await flushPromises()
    expect(postMock).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('选中项目后恢复 → 请求体带 business_node_id = 该项目节点', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await openRestoreDialog(wrapper)

    await wrapper.find('#restore-target-node').setValue(PROJECT_A)
    await flushPromises()

    const confirm = confirmRestoreButton(wrapper)
    expect(confirm.attributes('disabled')).toBeUndefined()
    await confirm.trigger('click')
    await flushPromises()

    const body = deletionBody()
    expect(body).toMatchObject({
      mode: 'restore',
      confirm: false,
      business_node_id: PROJECT_A,
      expected_revision: '4',
    })
    expect(typeof body.command_id).toBe('string')

    wrapper.unmount()
  })

  it('库里只有一个项目 → 自动带出，不用用户再选', async () => {
    nodesFixture = nodesFixture.filter((node) => node.node_id !== PROJECT_B)
    primeApi()
    const wrapper = await mountAssetsPage()
    await openRestoreDialog(wrapper)

    expect((wrapper.find('#restore-target-node').element as HTMLSelectElement).value).toBe(PROJECT_A)
    const confirm = confirmRestoreButton(wrapper)
    expect(confirm.attributes('disabled')).toBeUndefined()

    await confirm.trigger('click')
    await flushPromises()
    expect(deletionBody().business_node_id).toBe(PROJECT_A)

    wrapper.unmount()
  })

  it('库里没有 project 节点 → disabled + 提示先建项目，零请求', async () => {
    // 只有库根与品牌：品牌节点不是素材归属项目，不能当恢复落点
    nodesFixture = nodesFixture.filter(
      (node) => node.node_id === ROOT || node.node_id === BRAND,
    )
    primeApi()
    const wrapper = await mountAssetsPage()
    await openRestoreDialog(wrapper)

    const confirm = confirmRestoreButton(wrapper)
    expect(confirm.attributes('disabled')).toBeDefined()
    expect(confirm.attributes('title')).toContain('当前库没有可恢复到的项目节点')
    expect(confirm.attributes('title')).toContain('请先在「管理品牌 / 项目」里创建项目')

    await confirm.trigger('click')
    await flushPromises()
    expect(postMock).not.toHaveBeenCalled()

    wrapper.unmount()
  })
})

describe('soft / purge 不带归属项目（回归守卫）', () => {
  it('soft（移入回收站）→ 请求体没有 business_node_id', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    // `.asset-del` 是 Button 组件的根 span，真正可点的是里面的 button
    const delButton = wrapper.find('.asset-del').find('button')
    expect(delButton.exists(), '素材卡应有「移入回收站」').toBe(true)
    await delButton.trigger('click')
    await flushPromises()

    const confirm = findButton(wrapper, '确认移入回收站')
    expect(confirm.attributes('disabled')).toBeUndefined()
    await confirm.trigger('click')
    await flushPromises()

    const body = deletionBody()
    expect(body.mode).toBe('soft')
    expect('business_node_id' in body).toBe(false)

    wrapper.unmount()
  })

  it('purge（彻底删除）→ 请求体没有 business_node_id', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await findButton(wrapper, '回收站 (1)').trigger('click')
    await flushPromises()

    const purgeButton = wrapper.find('.recycle-list').findAll('button')[1]
    expect(purgeButton?.text()).toBe('彻底删除')
    await purgeButton!.trigger('click')
    await flushPromises()

    const confirm = findButton(wrapper, '确认彻底删除')
    await confirm.trigger('click')
    await flushPromises()

    const body = deletionBody()
    expect(body.mode).toBe('purge')
    expect(body.confirm).toBe(true)
    expect('business_node_id' in body).toBe(false)

    wrapper.unmount()
  })
})

describe('恢复失败的两种人话', () => {
  it('409（目标项目下已有同 sha256 素材）→ 提示换一个项目', async () => {
    primeApi({
      deletionError: new ApiError({
        kind: 'http',
        httpStatus: 409,
        code: 'E0005',
        message: '该节点下已存在相同内容的素材',
        data: { reason: 'UNIQUE_CONFLICT' },
      }),
    })
    const wrapper = await mountAssetsPage()
    await openRestoreDialog(wrapper)
    await wrapper.find('#restore-target-node').setValue(PROJECT_A)
    await flushPromises()
    await confirmRestoreButton(wrapper).trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('该项目下已存在相同内容的素材，请选择其它项目')

    wrapper.unmount()
  })

  it('400（服务端说缺归属项目）→ 提示选择归属项目', async () => {
    primeApi({
      deletionError: new ApiError({
        kind: 'http',
        httpStatus: 400,
        code: 'E0001',
        message: '恢复素材需要指定归属项目',
      }),
    })
    const wrapper = await mountAssetsPage()
    await openRestoreDialog(wrapper)
    await wrapper.find('#restore-target-node').setValue(PROJECT_A)
    await flushPromises()
    await confirmRestoreButton(wrapper).trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('请选择恢复后归属的项目')

    wrapper.unmount()
  })
})
