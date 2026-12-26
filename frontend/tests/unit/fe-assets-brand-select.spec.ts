/**
 * `/assets` 品牌筛选 + 品牌名的守卫（用户报障：「选不同品牌，项目都展示一样的」；
 * 「品牌要显示实际名称」）。
 *
 * 三件事：
 * 1. 品牌是项目的父级 → 切品牌后项目列表**必须跟着收窄**（原实现完全没用
 *    `selectedBrandId`，遍历全库节点分组，所以切谁都一样）；
 * 2. 品牌名取业务节点 `display_name`（`asset_brand_profile` 没有 name 列，
 *    `logo_rules` 实测是 `{}`），否则一律显示「品牌 1 / 品牌 2」；
 * 3. 切品牌后若原选中的项目已不可见 → 重置为「全部项目」，否则上传落点与
 *    「共 N 个」会指向一个用户看不见的节点（又变成数字和列表对不上）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import type { AssetView, BrandView, BusinessNodeView } from '@/shared/api/types'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

import { api } from '@/app/providers/http'
import AssetsPage from '@/pages/assets/AssetsPage.vue'

const ROOT = 'nod_root'
/** 真实库里的两个品牌：名字都在 `asset_business_node.display_name`。 */
const BRAND_A = 'nod_bd_ceshi'
const BRAND_B = 'nod_bd_verify2'
const PA1 = 'nod_pa1'
const PA2 = 'nod_pa2'
const LIBRARY_TOTAL = 6

function brandView(brandId: string, overrides: Partial<BrandView> = {}): BrandView {
  // 实测数据：logo_rules 都是 {} → 名称只能靠节点 display_name；
  // 档案内容（slogan / 调性 / 人群）则是用户「创建或编辑」时填进 asset_brand_profile 的
  return {
    brand_id: brandId,
    slogan: null,
    tone_tags: [],
    target_audience: null,
    banned_words_zh: [],
    banned_words_en: [],
    brand_colors: [],
    font_spec: null,
    logo_rules: {},
    auth_channels: [],
    industry: null,
    revision: '1',
    tree_revision: null,
    created_at: '2026-12-01T00:00:00+00:00',
    updated_at: '2026-12-02T00:00:00+00:00',
    ...overrides,
  }
}

/** 两个品牌的档案内容不同，才能验证「切品牌 → 右侧档案真的换」。 */
const BRANDS: BrandView[] = [
  brandView(BRAND_A, {
    slogan: '一杯刚刚好',
    tone_tags: ['自然', '克制'],
    target_audience: '25-35 岁白领',
  }),
  brandView(BRAND_B, { slogan: '第二品牌主张', tone_tags: ['热烈'] }),
]

function nodesFixture(): BusinessNodeView[] {
  return [
    { node_id: ROOT, parent_node_id: null, node_type_code: 'library_root', display_name: null, asset_count: LIBRARY_TOTAL },
    { node_id: BRAND_A, parent_node_id: ROOT, node_type_code: 'brand', display_name: 'ceshi', asset_count: 2 },
    { node_id: BRAND_B, parent_node_id: ROOT, node_type_code: 'brand', display_name: 'verify2临时品牌', asset_count: 0 },
    { node_id: PA1, parent_node_id: BRAND_A, node_type_code: 'project', display_name: '春季上新', asset_count: 1 },
    { node_id: PA2, parent_node_id: BRAND_A, node_type_code: 'project', display_name: '夏季上新', asset_count: 1 },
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

function assetView(index: number, businessNodeId: string): AssetView {
  return {
    asset_id: `ast_${index}`,
    library_id: 'lib-1',
    business_node_id: businessNodeId,
    category_id: null,
    asset_type: 'image',
    file_key: `assets/lib-1/${index}.png`,
    sha256_hex: 'f'.repeat(64),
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
    revision: '1',
    created_at: '2026-12-13T00:00:00Z',
    updated_at: '2026-12-13T00:00:00Z',
  }
}

const getMock = api.get as unknown as Mock
const postMock = api.post as unknown as Mock

function primeApi(brandList: BrandView[] = BRANDS): void {
  const libraryItems = Array.from({ length: LIBRARY_TOTAL }, (_unused, index) =>
    assetView(index, PA1),
  )
  getMock.mockImplementation(async (path: string, options?: { query?: Record<string, unknown> }) => {
    const query = options?.query ?? {}
    if (path === '/api/v1/asset/brands') {
      // 按 limit/cursor 返回分页（与后端 Page<BrandView> 一致），适配品牌有界游标加载
      const limit = typeof query.limit === 'number' ? query.limit : 50
      const start = typeof query.cursor === 'string' && query.cursor !== '' ? Number(query.cursor) : 0
      const items = brandList.slice(start, start + limit)
      return { items, next_cursor: start + limit < brandList.length ? String(start + limit) : null }
    }
    if (path === '/api/v1/asset/business-nodes') {
      return { items: nodesFixture(), next_cursor: null }
    }
    if (path === '/api/v1/asset/assets') {
      const nodeId = query.business_node_id
      if (nodeId === PA2 || nodeId === BRAND_B) {
        return { items: [], next_cursor: null }
      }
      return { items: libraryItems, next_cursor: null }
    }
    if (path === '/api/v1/asset/categories') {
      return { items: [], next_cursor: null }
    }
    if (path.startsWith('/api/v1/asset/assets/')) {
      return libraryItems[0]
    }
    throw new Error(`unexpected path ${path}`)
  })
  postMock.mockImplementation(async (path: string, body?: Record<string, unknown>) => {
    if (path === '/api/v1/ai/brands') {
      const target = (brandList[0] ?? BRANDS[0])!
      return { ...target, logo_rules: body?.logo_rules ?? {}, revision: (BigInt(target.revision) + 1n).toString() }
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
  session.capabilities = ['asset_manage', 'brand_profile']
  // 品牌档案的保存按钮要求写凭据（缺 CSRF 会按设计禁用）
  session.csrfToken = 'csrf-test'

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

const brandSelect = (wrapper: ReturnType<typeof mount>) => wrapper.find('#brand-filter')
/** 打开右侧面板的「品牌档案」tab（默认落在「素材详情」）。 */
async function openBrandTab(wrapper: ReturnType<typeof mount>): Promise<void> {
  const tab = wrapper.findAll('[role="tab"]').find((item) => item.text().includes('品牌档案'))
  expect(tab, '右侧应有「品牌档案」tab').toBeTruthy()
  await tab!.trigger('click')
  await flushPromises()
}

/** 右侧「品牌档案」里的 slogan 输入框值（证明显示的是选中品牌的档案）。 */
const profileSlogan = (wrapper: ReturnType<typeof mount>) =>
  (wrapper.find('#bp-slogan').element as HTMLInputElement).value
const brandOptions = (wrapper: ReturnType<typeof mount>) =>
  brandSelect(wrapper).findAll('option').map((option) => option.text())

/** 「项目」区（`.bb-sec` 第 2 段）的 chip 文案。 */
function projectChips(wrapper: ReturnType<typeof mount>): string[] {
  const section = wrapper.findAll('.bb-sec')[1]
  expect(section, '应渲染「项目」区').toBeTruthy()
  return section!.findAll('.chip-btn').map((chip) => chip.text())
}

function uploadButton(wrapper: ReturnType<typeof mount>) {
  const button = wrapper.findAll('button').find((candidate) => candidate.text() === '批量上传素材')
  expect(button, '页头应有「批量上传素材」按钮').toBeTruthy()
  return button!
}

function totalCard(wrapper: ReturnType<typeof mount>): string {
  const card = wrapper.findAll('.stat-card')[0]
  expect(card, '应有「项目素材总数」统计卡').toBeTruthy()
  return card!.find('.sv').text()
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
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

describe('品牌下拉：只有具体品牌，且默认选中第一个', () => {
  it('选项 = 品牌数量，没有「全部品牌」；名称取节点 display_name', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    expect(brandOptions(wrapper)).toEqual(['ceshi', 'verify2临时品牌'])
    expect(brandOptions(wrapper)).toHaveLength(2)
    // 品牌分页首屏按契约上限 200 取（不再只读 50 条）
    expect(getMock).toHaveBeenCalledWith(
      '/api/v1/asset/brands',
      expect.objectContaining({
        query: expect.objectContaining({ limit: 200, library_id: 'lib-1' }),
      }),
    )
    expect(wrapper.text()).not.toContain('全部品牌')
    // 反例守卫：`logo_rules` 是空对象时不能渲染成「品牌 1 / 品牌 2」
    expect(wrapper.text()).not.toContain('品牌 1')

    wrapper.unmount()
  })

  it('加载完品牌后自动选中第一个（右侧品牌档案因此始终有对象）', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    expect((brandSelect(wrapper).element as HTMLSelectElement).value).toBe(BRAND_A)

    await openBrandTab(wrapper)
    expect(profileSlogan(wrapper)).toBe('一杯刚刚好')

    wrapper.unmount()
  })

  it('切到另一个品牌 → 右侧品牌档案换成该品牌的内容', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await openBrandTab(wrapper)
    expect(profileSlogan(wrapper)).toBe('一杯刚刚好')

    await brandSelect(wrapper).setValue(BRAND_B)
    await flushPromises()

    expect(profileSlogan(wrapper)).toBe('第二品牌主张')

    wrapper.unmount()
  })

  it('库里没有品牌档案 → 下拉禁用，档案面板说明「还没有品牌档案」', async () => {
    primeApi([])
    const wrapper = await mountAssetsPage()

    expect(brandSelect(wrapper).attributes('disabled')).toBeDefined()
    // 品牌栏与右侧档案各自说明「没有品牌」，不留一句假的「选一个品牌」
    expect(wrapper.text()).toContain('暂无品牌档案')
    await openBrandTab(wrapper)
    expect(wrapper.text()).toContain('当前素材库还没有品牌档案')
    expect(wrapper.find('#bp-slogan').exists()).toBe(false)

    wrapper.unmount()
  })
})

describe('切品牌 → 项目列表跟着收窄', () => {
  it('默认「全部品牌」列出所有项目；选 ceshi 只剩它的项目，选 verify2 一个都没有', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    // 默认：不筛品牌 → 两个项目都在（与改造前的一致视图）
    expect(projectChips(wrapper)).toEqual(['全部项目', '春季上新', '夏季上新'])

    await brandSelect(wrapper).setValue(BRAND_A)
    await flushPromises()
    expect(projectChips(wrapper)).toEqual(['全部项目', '春季上新', '夏季上新'])

    // verify2 品牌下没有项目 → 清空，且上传被禁用并说清原因
    await brandSelect(wrapper).setValue(BRAND_B)
    await flushPromises()
    expect(projectChips(wrapper)).toEqual(['全部项目'])

    const button = uploadButton(wrapper)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('title')).toContain('「verify2临时品牌」下还没有项目')
    expect(postMock).not.toHaveBeenCalled()

    wrapper.unmount()
  })
})

describe('项目区不插品牌分组头（品牌由下拉表达）', () => {
  it('项目 chip 只有「全部项目 + 项目名」，DOM 里没有 .chip-group', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    expect(projectChips(wrapper)).toEqual(['全部项目', '春季上新', '夏季上新'])
    expect(wrapper.findAll('.chip-group')).toHaveLength(0)
    // 品牌名只应出现在下拉里，不在项目 chip 区
    const projectSection = wrapper.findAll('.bb-sec')[1]
    expect(projectSection!.text()).not.toContain('ceshi')
    expect(projectSection!.text()).not.toContain('verify2临时品牌')

    wrapper.unmount()
  })
})

describe('多级标签弹窗文案按原型（不是 DDL 技术说明）', () => {
  it('显示「品牌 / 项目 · 支持任意层级，标签可应用到素材打标」，且用真实品牌名', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await brandSelect(wrapper).setValue(BRAND_A)
    await flushPromises()

    const chip = wrapper.findAll('.chip-btn').find((candidate) => candidate.text() === '春季上新')
    await chip!.trigger('click')
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((candidate) => candidate.text() === '多级标签')!
      .trigger('click')
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('支持任意层级，标签可应用到素材打标')
    expect(text).toContain('ceshi / 春季上新')
    // 用户界面不该出现 DDL / 字段名
    expect(text).not.toContain('DDL')
    expect(text).not.toContain('category_id')

    wrapper.unmount()
  })

  it('选中品牌但未选项目时写「品牌名 / 全部项目」，不出现 undefined', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    await wrapper
      .findAll('button')
      .find((candidate) => candidate.text() === '多级标签')!
      .trigger('click')
    await flushPromises()

    // 默认已选中首个品牌，项目未选 → 「品牌名 / 全部项目」
    expect(wrapper.text()).toContain('ceshi / 全部项目 · 支持任意层级')
    expect(wrapper.text()).not.toContain('undefined')

    wrapper.unmount()
  })
})

describe('统计行文案必须与列表实际范围一致', () => {
  it('选了品牌但未选项目 → 列表与统计按该品牌节点子树过滤（不再展示全库）', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    await brandSelect(wrapper).setValue(BRAND_A)
    await flushPromises()

    const line = wrapper.find('[data-testid="assets-scope-line"]').text()
    expect(line).toContain('全部项目')
    // 选 BRAND_A：统计卡跟随品牌节点 asset_count=2；列表 fixture 对品牌节点未细分（仍返回 6 条），
    // 文案里品牌名与「按品牌过滤」必须出现
    expect(line).toContain('ceshi · 全部项目（按品牌过滤）')
    expect(line).toContain('共 2 个')

    wrapper.unmount()
  })

  it('默认（自动选中首个品牌、未选项目）→ 统计与列表均按首个品牌节点过滤', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()

    const line = wrapper.find('[data-testid="assets-scope-line"]').text()
    // 默认选中 BRAND_A（asset_count=2），不是库根 6；文案按品牌过滤
    expect(line).toContain('ceshi · 全部项目（按品牌过滤）')
    expect(line).toContain(`共 ${2} 个`)

    wrapper.unmount()
  })

  it('库里没有品牌档案 → 只说「全部项目」，不加品牌相关提示', async () => {
    primeApi([])
    const wrapper = await mountAssetsPage()

    const line = wrapper.find('[data-testid="assets-scope-line"]').text()
    expect(line).toBe(`全部项目 · 共 ${LIBRARY_TOTAL} 个，当前显示 ${LIBRARY_TOTAL} 个`)

    wrapper.unmount()
  })

  it('选了具体项目 → 品牌名与项目确实对应，照旧写全', async () => {
    primeApi()
    const wrapper = await mountAssetsPage({ business_node_id: PA1 })
    await flushPromises()

    const line = wrapper.find('[data-testid="assets-scope-line"]').text()
    expect(line).toContain('ceshi')
    expect(line).toContain('已按项目过滤')
    expect(line).toContain('共 1 个')

    wrapper.unmount()
  })

  it('从品牌页「全部素材」进来（business_node_id=品牌节点）→ 按品牌过滤，下拉同步到该品牌', async () => {
    primeApi()
    const wrapper = await mountAssetsPage({ business_node_id: BRAND_B })
    await flushPromises()

    // 品牌节点不能被当成项目清掉：列表请求带的是品牌节点，scope 行写明「按品牌过滤」
    expect(getMock).toHaveBeenCalledWith(
      '/api/v1/asset/assets',
      expect.objectContaining({
        query: expect.objectContaining({ business_node_id: BRAND_B }),
      }),
    )
    const line = wrapper.find('[data-testid="assets-scope-line"]').text()
    expect(line).toContain('verify2临时品牌')
    expect(line).toContain('已按品牌过滤')
    expect((brandSelect(wrapper).element as HTMLSelectElement).value).toBe(BRAND_B)

    wrapper.unmount()
  })
})

describe('品牌档案「品牌名称」不能是空输入框', () => {
  it('名称输入框显示品牌节点的 display_name（`logo_rules` 为空时不再空白）', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await openBrandTab(wrapper)

    expect((wrapper.find('#bp-name').element as HTMLInputElement).value).toBe('ceshi')

    // 切到另一个品牌，输入框跟着换成该节点的名字
    await brandSelect(wrapper).setValue(BRAND_B)
    await flushPromises()
    expect((wrapper.find('#bp-name').element as HTMLInputElement).value).toBe('verify2临时品牌')

    wrapper.unmount()
  })

  it('`logo_rules.name` 有值 → 以它为准，不被节点名覆盖（用户显式填过的是用户意图）', async () => {
    primeApi([
      brandView(BRAND_A, { logo_rules: { name: '某显式名称' } }),
      brandView(BRAND_B),
    ])
    const wrapper = await mountAssetsPage()
    await openBrandTab(wrapper)

    expect((wrapper.find('#bp-name').element as HTMLInputElement).value).toBe('某显式名称')

    wrapper.unmount()
  })

  it('保存仍然把名称写进 logo_rules.name（保存路径未被改坏）', async () => {
    primeApi()
    const wrapper = await mountAssetsPage()
    await openBrandTab(wrapper)

    const nameInput = wrapper.find('#bp-name')
    await nameInput.setValue('新品牌名')
    await flushPromises()

    const saveButton = wrapper
      .findAll('button')
      .find((item) => item.text().includes('保存品牌档案'))
    expect(saveButton, '品牌档案应有「保存」按钮').toBeTruthy()
    await saveButton!.trigger('click')
    await flushPromises()
    await flushPromises()

    const call = postMock.mock.calls.find((item) => item[0] === '/api/v1/ai/brands')
    expect(call, '应发品牌 upsert').toBeTruthy()
    const body = call?.[1] as Record<string, unknown>
    expect((body.logo_rules as Record<string, unknown>).name).toBe('新品牌名')
    expect(body.brand_id).toBe(BRAND_A)

    wrapper.unmount()
  })
})

describe('从品牌页「进入素材库 →」带项目直达', () => {
  it('品牌自动选中该项目所属品牌（不是列表第一个），项目 chip 也选中该项目', async () => {
    // 品牌顺序故意反过来：第一个是 BRAND_B，而 URL 里的项目属于 BRAND_A
    primeApi([BRANDS[1]!, BRANDS[0]!])
    const wrapper = await mountAssetsPage({ business_node_id: PA1 })
    await flushPromises()
    await flushPromises()

    expect((brandSelect(wrapper).element as HTMLSelectElement).value).toBe(BRAND_A)
    expect(
      wrapper.findAll('.chip-btn').filter((chip) => chip.classes('active')).map((chip) => chip.text()),
    ).toEqual(['春季上新'])

    wrapper.unmount()
  })
})

describe('切品牌 → 选中项目与统计自动跟着变', () => {
  it('原选中项目在新品牌下不可见 → 重置为「全部项目」，统计不再残留旧项目的数', async () => {
    primeApi()
    const wrapper = await mountAssetsPage({ business_node_id: PA1 })
    await flushPromises()

    // 进来时 URL 带的项目生效：统计卡 = 该项目 asset_count
    expect(totalCard(wrapper)).toBe('1')
    const activeBefore = wrapper.findAll('.chip-btn').filter((chip) => chip.classes('active'))
    expect(activeBefore.map((chip) => chip.text())).toEqual(['春季上新'])

    await brandSelect(wrapper).setValue(BRAND_B)
    await flushPromises()
    await flushPromises()

    // 项目已不可见 → 过滤条件被重置为「全部项目」
    const activeAfter = wrapper.findAll('.chip-btn').filter((chip) => chip.classes('active'))
    expect(activeAfter.map((chip) => chip.text())).toEqual(['全部项目'])
    // 统计回到当前品牌节点口径（BRAND_B asset_count=0），不是上一个项目的 1，也不是库根 6
    expect(totalCard(wrapper)).toBe('0')

    wrapper.unmount()
  })
})
