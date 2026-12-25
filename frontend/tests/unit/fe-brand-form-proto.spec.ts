/**
 * 「添加品牌」弹窗与原型一致性（`docs/materials/SparkRise(2).html` MD5
 * aeadc03196d8c9b5c7c234ed932910b9）。
 *
 * 断的是**用户看得见的结构**，不是内部实现：
 * - 只有一个品牌表单弹窗，8 个字段的**顺序与 label 文案逐字对齐**原型
 *   `renderBrandForm`（`:1165-1180`）；
 * - 三个必填带 `*`（原型 A 里禁用词**没有** `*`，只有档案 tab 才有）；
 * - 两列布局用原型 `.form-grid`（`:132`）；
 * - 产品图片视图默认「6 视图」（原型 `productViews:'6'`）；
 * - 品牌配色写进 `brand_colors`（后端 `BrandUpsertRequest.brand_colors`）；
 * - 保存后**关弹窗** + toast（原型保存后回到品牌列表，不停在弹窗里）。
 *
 * 另有一条「必填为空被前端拦住、一个请求都不发」——三个 `*` 如果只是画上去的
 * 装饰，这条会红。
 */

import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import BrandsPage from '@/pages/brands/BrandsPage.vue'
import { useSessionStore } from '@/app/providers/session'
import type { BrandView, BusinessNodeView } from '@/shared/api/types'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

const brand: BrandView = {
  brand_id: 'brand-1',
  slogan: '让好内容被看见',
  tone_tags: ['温柔'],
  target_audience: '通勤女性',
  banned_words_zh: [],
  banned_words_en: [],
  brand_colors: ['#6C4CF6', '#FF9A5B'],
  font_spec: null,
  logo_rules: {},
  auth_channels: [],
  industry: '美妆',
  revision: '2',
  tree_revision: null,
  created_at: '2026-12-01T00:00:00+00:00',
  updated_at: '2026-12-02T00:00:00+00:00',
}

const node = (over: Partial<BusinessNodeView>): BusinessNodeView => ({
  node_id: 'nod-x',
  library_id: 'library-1',
  parent_node_id: null,
  node_type_code: 'company',
  display_name: null,
  profile_kind: null,
  asset_count: 0,
  attributes: {},
  sort_order: 0,
  revision: '1',
  tree_revision: '7',
  ...over,
})

const rootNode = node({ node_id: 'nod-root', node_type_code: 'library_root' })
const brandNode = node({
  node_id: 'brand-1',
  parent_node_id: 'nod-root',
  node_type_code: 'brand',
  display_name: '春野茶',
})

interface Call {
  method: string
  path: string
  body: Record<string, unknown> | null
  headers: Record<string, string>
}

let calls: Call[] = []
/** 该品牌下的项目节点：产品级三字段的合法落点。 */
let projectNodes: BusinessNodeView[] = []
/** 归属项目已有的产品档案；`null` = 还没有档案（GET 返回 404）。 */
let productProfileFields: Record<string, unknown> | null = null
/**
 * 档案行当前 revision。**有状态**：PATCH 成功就 +1（后端行为），
 * 这样「连续保存两次」才能验到「回写新 revision」而不是每轮都拿同一个值。
 */
let profileRevision = '0'
/** 记录一次 PATCH 是否因为 If-Match 失配被拒（模拟后端 409）。 */
let profileConflict = false

const project = (over: Partial<BusinessNodeView>): BusinessNodeView =>
  node({ node_type_code: 'project', parent_node_id: 'brand-1', tree_revision: '7', ...over })

function stubApi(): void {
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const parsed = new URL(url, 'http://localhost')
    const method = init?.method ?? 'GET'
    const headers = (init?.headers ?? {}) as Record<string, string>
    const body =
      typeof init?.body === 'string' ? (JSON.parse(init.body) as Record<string, unknown>) : null
    calls.push({ method, path: parsed.pathname, body, headers })

    // 业务资料先判：它和节点 PATCH 同前缀，只差结尾的 /profile
    if (parsed.pathname.endsWith('/profile')) {
      if (method === 'GET') {
        return productProfileFields === null
          ? jsonResponse(404, {
              error: 'E0004',
              message: '业务资料不存在',
              trace_id: 'trace-no-profile',
              data: {},
            })
          : jsonResponse(200, {
              node_id: parsed.pathname.split('/')[5],
              profile_kind: 'product',
              fields: productProfileFields,
              revision: profileRevision,
            })
      }
      // 模拟后端 `2b5f849` 的真乐观锁：比对**档案行** revision 字符串，首写只接受 '0'
      const expected = headers['If-Match'] ?? '0'
      const current = productProfileFields === null ? '0' : profileRevision
      if (profileConflict || expected !== current) {
        return jsonResponse(409, {
          error: 'E0009',
          message: '业务资料已变化，请刷新后重试',
          trace_id: 'trace-cas',
          data: {},
        })
      }
      // 修订号是十进制字符串：用 BigInt 递增，不能 Number() 丢精度
      profileRevision = (BigInt(current) + 1n).toString()
      productProfileFields = (body?.fields as Record<string, unknown>) ?? {}
      return jsonResponse(200, {
        node_id: parsed.pathname.split('/')[5],
        profile_kind: 'product',
        fields: productProfileFields,
        revision: profileRevision,
      })
    }
    if (method === 'PATCH' && parsed.pathname.startsWith('/api/v1/asset/business-nodes/')) {
      return jsonResponse(200, { ...brandNode, display_name: String(body?.display_name ?? '') })
    }
    if (parsed.pathname === '/api/v1/asset/business-nodes') {
      if (method === 'POST') {
        return jsonResponse(201, {
          ...rootNode,
          node_id: 'nod-new',
          parent_node_id: body?.parent_node_id ?? null,
          node_type_code: 'brand',
          display_name: (body?.display_name as string | null) ?? null,
          revision: '1',
          tree_revision: '8',
        })
      }
      return jsonResponse(200, {
        items: [rootNode, brandNode, ...projectNodes],
        next_cursor: null,
      })
    }
    if (parsed.pathname === '/api/v1/asset/business-context') {
      return jsonResponse(200, {
        library_id: 'library-1',
        node_id: parsed.searchParams.get('node_id') ?? 'brand-1',
        path_node_ids: [],
        tree_revision: '7',
      })
    }
    if (parsed.pathname === '/api/v1/ai/brands') {
      return jsonResponse(201, {
        ...brand,
        brand_id: String(body?.brand_id ?? ''),
        brand_colors: body?.brand_colors ?? [],
        tree_revision: '8',
      })
    }
    if (parsed.pathname === '/api/v1/asset/brands') {
      return jsonResponse(200, { items: [brand], next_cursor: null })
    }
    if (parsed.pathname.startsWith('/api/v1/asset/brands/')) {
      return jsonResponse(200, brand)
    }
    if (
      parsed.pathname === '/api/v1/asset/assets' ||
      parsed.pathname === '/api/v1/asset/categories'
    ) {
      return jsonResponse(200, { items: [], next_cursor: null })
    }
    return jsonResponse(404, {
      error: 'E0004',
      message: '未预期的请求',
      trace_id: 'trace-unexpected',
      data: {},
    })
  })
}

async function mountPage() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.tenantId = 'tenant-1'
  session.libraryId = 'library-1'
  session.capabilities = ['brand_profile', 'asset_manage']
  session.csrfToken = 'csrf-test'

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/brands', component: BrandsPage },
      { path: '/assets', component: { template: '<div>assets</div>' } },
    ],
  })
  await router.push('/brands')
  await router.isReady()

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const wrapper = mount(
    { template: '<router-view />' },
    { global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] } },
  )
  await flushPromises()
  return { wrapper }
}

function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find((btn) => btn.text() === text)
}

/** 品牌表单那个 `<dialog>`：`#bfName` 是它独有的，用来自证「只有一个表单」。 */
function brandDialog(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll('.sr-dialog').find((dialog) => dialog.find('#bfName').exists())
}

function isOpen(wrapper: ReturnType<typeof mount>): boolean {
  return brandDialog(wrapper)?.attributes('open') !== undefined
}

beforeEach(() => {
  calls = []
  projectNodes = []
  productProfileFields = null
  profileRevision = '0'
  profileConflict = false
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

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('品牌弹窗结构对齐原型 renderBrandForm', () => {
  it('只有一个品牌表单，8 个字段的顺序与 label 文案逐字对齐原型', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()

    // 品牌表单只有一份（不再有「新建」+「品牌档案」两个弹窗各管一半字段）
    expect(wrapper.findAll('#bfName')).toHaveLength(1)
    expect(brandDialog(wrapper)!.find('.sr-dialog__title').text()).toBe('新建品牌')

    // 原型 `.form-grid` 两列里的 8 个字段，按原型顺序
    const grid = brandDialog(wrapper)!.findAll('.form-grid')[0]!
    const labels = grid.findAll('.field > label').map((label) => label.text())
    expect(labels).toEqual([
      '品牌名称 *',
      'Slogan',
      '调性标签 *',
      '目标人群 *',
      '禁用词（逗号分隔）',
      '产品图片视图',
      '产品价格 / 优惠信息',
      '消费场景',
    ])

    // placeholder 照原型抄
    expect(brandDialog(wrapper)!.find('#bfPrice').attributes('placeholder')).toBe(
      '例如：¥29.9 起 · 第二件半价',
    )
    expect(brandDialog(wrapper)!.find('#bfScene').attributes('placeholder')).toBe(
      '例如：通勤 / 办公室',
    )

    wrapper.unmount()
  })

  it('三个必填带星号（品牌名称 / 调性标签 / 目标人群），禁用词没有', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()

    const grid = brandDialog(wrapper)!.findAll('.form-grid')[0]!
    const required = grid
      .findAll('.field > label')
      .filter((label) => label.find('.req').exists())
      .map((label) => label.text().replace(' *', ''))
    expect(required).toEqual(['品牌名称', '调性标签', '目标人群'])
    // 原型 A 的禁用词**没有** `*`
    expect(required).not.toContain('禁用词（逗号分隔）')

    wrapper.unmount()
  })

  it('布局用原型 `.form-grid` 两列（窄屏转单列由 CSS 兜）', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()

    const grids = brandDialog(wrapper)!.findAll('.form-grid')
    expect(grids.length).toBeGreaterThan(0)
    // 8 个原型字段落在同一个两列网格里
    expect(grids[0]!.findAll('.field')).toHaveLength(8)
    // 旧的单列 `.bm-form` 必须已经不存在
    expect(brandDialog(wrapper)!.find('.bm-form').exists()).toBe(false)

    wrapper.unmount()
  })

  it('产品图片视图是 3/6 的 select，默认「6 视图」', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()

    const select = brandDialog(wrapper)!.find('select#bfViews')
    expect(select.exists()).toBe(true)
    expect(select.findAll('option').map((option) => option.text())).toEqual(['3 视图', '6 视图'])
    expect((select.element as HTMLSelectElement).value).toBe('6')

    wrapper.unmount()
  })

  it('必填为空时保存被前端拦住，一个写请求都不发', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('请填写品牌名称')
    expect(calls.filter((call) => call.method !== 'GET')).toEqual([])
    // 弹窗没被关掉：用户能接着改
    expect(isOpen(wrapper)).toBe(true)

    // 只补名称还不够，调性标签也是必填
    await wrapper.find('#bfName').setValue('星野咖啡')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('请填写调性标签')
    expect(calls.filter((call) => call.method !== 'GET')).toEqual([])

    // 逐字段反馈：缺「调性标签」时红框 + 行内错误绑在 #bfTone 所属的 .field 上，
    // 不再是底部一行脱离字段的红字（用户反馈「填了标签还是不能添加」）
    const toneField = wrapper.find('#bfTone').element.closest('.field') as HTMLElement
    expect(toneField.className).toContain('is-invalid')
    expect(wrapper.find('#bfToneError').exists()).toBe(true)
    expect(wrapper.find('#bfTone').attributes('aria-invalid')).toBe('true')
    // 填上后该字段错误立即清除
    await wrapper.find('#bfTone').setValue('温柔')
    await flushPromises()
    expect(wrapper.find('#bfToneError').exists()).toBe(false)
    expect((wrapper.find('#bfTone').element.closest('.field') as HTMLElement).className).not.toContain('is-invalid')

    wrapper.unmount()
  })
})

describe('品牌弹窗写入', () => {
  it('品牌配色写进 brand_colors，中英禁用词分两组', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    await wrapper.find('#bfName').setValue('星野咖啡')
    await wrapper.find('#bfTone').setValue('温柔、克制')
    await wrapper.find('#bfAudience').setValue('通勤女性')
    await wrapper.find('#bfBanned').setValue('最,第一')
    await wrapper.find('#bfBannedEn').setValue('best, No.1')
    await wrapper.find('#bfColor').setValue('#6C4CF6 #FF9A5B')
    await flushPromises()

    // 色卡预览按 hex 画圆点
    expect(brandDialog(wrapper)!.findAll('.swatch-dot')).toHaveLength(2)

    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const write = calls.find((call) => call.path === '/api/v1/ai/brands')!
    expect(write.body!.brand_colors).toEqual(['#6C4CF6', '#FF9A5B'])
    expect(write.body!.banned_words_zh).toEqual(['最', '第一'])
    expect(write.body!.banned_words_en).toEqual(['best', 'No.1'])
    expect(write.body!.tone_tags).toEqual(['温柔', '克制'])

    wrapper.unmount()
  })

  it('保存后关弹窗 + toast「品牌已保存：X」', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    expect(isOpen(wrapper)).toBe(true)

    await wrapper.find('#bfName').setValue('星野咖啡')
    await wrapper.find('#bfTone').setValue('温柔')
    await wrapper.find('#bfAudience').setValue('通勤女性')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    expect(isOpen(wrapper)).toBe(false)
    expect(wrapper.find('.bm-toast').text()).toBe('品牌已保存：星野咖啡')
    // 回到品牌列表，不是停在弹窗里
    expect(wrapper.findAll('.bm-brand').length).toBeGreaterThan(0)

    wrapper.unmount()
  })

  it('编辑品牌用同一个表单，标题带品牌名，回填配色与禁用词', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    const head = wrapper.findAll('.bm-brand')[0]!.find('.bm-head')
    await head.findAll('button').find((btn) => btn.text() === '编辑')!.trigger('click')
    await flushPromises()

    expect(brandDialog(wrapper)!.find('.sr-dialog__title').text()).toBe('编辑品牌：春野茶')
    expect((wrapper.find('#bfName').element as HTMLInputElement).value).toBe('春野茶')
    expect((wrapper.find('#bfColor').element as HTMLInputElement).value).toBe('#6C4CF6、#FF9A5B')
    expect(brandDialog(wrapper)!.findAll('.swatch-dot')).toHaveLength(2)

    wrapper.unmount()
  })
})

/**
 * 三个产品级字段的落点：`asset_product_profile`，挂在**项目节点**上
 * （DDL `db/ddl-DB-02.sql:550`：product_views「从原brand字段移入」）。
 * 品牌下没有项目 → 置灰 + 说明；只有一个项目 → 自动带出；多个 → 必须选。
 */
describe('产品级三字段的归属项目与写入', () => {
  async function openEdit() {
    stubApi()
    const { wrapper } = await mountPage()
    const head = wrapper.findAll('.bm-brand')[0]!.find('.bm-head')
    await head.findAll('button').find((btn) => btn.text() === '编辑')!.trigger('click')
    await flushPromises()
    return wrapper
  }

  function profilePatches() {
    return calls.filter((call) => call.method === 'PATCH' && call.path.endsWith('/profile'))
  }

  it('品牌下没有项目：三个字段置灰 + 常驻说明，品牌级照常保存且不写产品档案', async () => {
    projectNodes = []
    const wrapper = await openEdit()

    expect((wrapper.find('#bfViews').element as HTMLSelectElement).disabled).toBe(true)
    expect((wrapper.find('#bfPrice').element as HTMLInputElement).disabled).toBe(true)
    expect((wrapper.find('#bfScene').element as HTMLInputElement).disabled).toBe(true)
    expect(wrapper.text()).toContain('需先在该品牌下创建项目后填写')

    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    // 品牌级字段正常存（不因为产品级为空而阻塞）
    expect(calls.some((call) => call.path === '/api/v1/ai/brands')).toBe(true)
    expect(profilePatches()).toHaveLength(0)
    expect(isOpen(wrapper)).toBe(false)

    wrapper.unmount()
  })

  it('只有一个项目：自动带出，并把三字段写成 AS-37 product 资料', async () => {
    projectNodes = [project({ node_id: 'nod-proj-1', display_name: '春季上新', revision: '4' })]
    const wrapper = await openEdit()

    // 自动带出，不需要用户手动选
    expect((wrapper.find('#bfProject').element as HTMLSelectElement).value).toBe('nod-proj-1')
    expect((wrapper.find('#bfViews').element as HTMLSelectElement).disabled).toBe(false)

    await wrapper.find('#bfViews').setValue('3')
    await wrapper.find('#bfPrice').setValue('¥29.9 起 · 第二件半价')
    await wrapper.find('#bfScene').setValue('通勤 / 办公室')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const patches = profilePatches()
    expect(patches).toHaveLength(1)
    expect(patches[0]!.path).toBe('/api/v1/asset/business-nodes/nod-proj-1/profile')
    expect(patches[0]!.body).toEqual({
      profile_kind: 'product',
      fields: {
        product_views: { views: 3 },
        price_amount: '29.9',
        currency: 'CNY',
        scenes: ['通勤', '办公室'],
      },
    })
    // `If-Match` 必带且是真乐观锁（后端 `2b5f849`）：首次写入只能传 0，
    // 传节点自己的 revision 会被 409 打回来
    expect(patches[0]!.headers['If-Match']).toBe('0')
    // 绝不写品牌节点本身
    expect(patches.some((call) => call.path.includes('/brand-1/'))).toBe(false)

    wrapper.unmount()
  })

  it('价格识别不出金额：不写价格（两个都留空）+ 轻提示，但照常保存', async () => {
    projectNodes = [project({ node_id: 'nod-proj-1', display_name: '春季上新', revision: '4' })]
    const wrapper = await openEdit()

    await wrapper.find('#bfPrice').setValue('第二件半价')
    await flushPromises()
    expect(wrapper.text()).toContain('未识别到金额')

    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const fields = profilePatches()[0]!.body!.fields as Record<string, unknown>
    // 金额与币种必须成对：识别不出就两个都是 null，不瞎猜、也不单给币种
    expect(fields.price_amount).toBeNull()
    expect(fields.currency).toBeNull()

    wrapper.unmount()
  })

  it('多个项目：未选归属项目时保存被拦截并给提示', async () => {
    projectNodes = [
      project({ node_id: 'nod-proj-1', display_name: '春季上新', revision: '4' }),
      project({ node_id: 'nod-proj-2', display_name: '夏季大促', revision: '5' }),
    ]
    const wrapper = await openEdit()

    expect((wrapper.find('#bfProject').element as HTMLSelectElement).value).toBe('')
    await wrapper.find('#bfPrice').setValue('¥19.9')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('请选择这三个产品字段归属的项目')
    expect(calls.filter((call) => call.method !== 'GET')).toEqual([])

    // 选了项目后就能存，且写到选中的那个
    await wrapper.find('#bfProject').setValue('nod-proj-2')
    await flushPromises()
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const patches = profilePatches()
    expect(patches).toHaveLength(1)
    expect(patches[0]!.path).toBe('/api/v1/asset/business-nodes/nod-proj-2/profile')
    expect(patches[0]!.headers['If-Match']).toBe('0')

    wrapper.unmount()
  })

  it('归属项目已有产品档案：回填三字段，If-Match 用**档案行** revision（不是节点 revision）', async () => {
    // 节点 revision=4、档案行 revision=8：两者独立，传节点值必 409
    projectNodes = [project({ node_id: 'nod-proj-1', display_name: '春季上新', revision: '4' })]
    productProfileFields = {
      product_views: { views: 3 },
      price_amount: '29.900000',
      currency: 'CNY',
      scenes: ['通勤', '办公室'],
    }
    profileRevision = '8'
    const wrapper = await openEdit()
    await flushPromises()

    expect((wrapper.find('#bfViews').element as HTMLSelectElement).value).toBe('3')
    // DECIMAL(18,6) 的尾零去掉再显示
    expect((wrapper.find('#bfPrice').element as HTMLInputElement).value).toBe('¥29.9')
    expect((wrapper.find('#bfScene').element as HTMLInputElement).value).toBe('通勤 / 办公室')

    await wrapper.find('#bfScene').setValue('通勤')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    expect(profilePatches()[0]!.headers['If-Match']).toBe('8')
    // 反面断言：绝不能是节点 revision，也不能是 0
    expect(profilePatches()[0]!.headers['If-Match']).not.toBe('4')
    expect(profilePatches()[0]!.headers['If-Match']).not.toBe('0')
    // 乐观锁放行 → 没有「产品级资料写入失败」的 warning
    expect(wrapper.text()).not.toContain('产品级资料写入失败')

    wrapper.unmount()
  })

  it('连续保存两次：第二次用回写的新 revision，不会「存一次之后就一直 409」', async () => {
    projectNodes = [project({ node_id: 'nod-proj-1', display_name: '春季上新', revision: '4' })]
    const wrapper = await openEdit()
    await flushPromises()

    // 第一次：首写，If-Match 必须是 0（后端「行不存在只接受 0」）
    await wrapper.find('#bfPrice').setValue('¥29.9')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()
    expect(profilePatches()[0]!.headers['If-Match']).toBe('0')
    expect(wrapper.text()).not.toContain('产品级资料写入失败')

    // 第二次：重新打开会 GET 回新 revision（1），保存必须带 1 而不是 0
    const head = wrapper.findAll('.bm-brand')[0]!.find('.bm-head')
    await head.findAll('button').find((btn) => btn.text() === '编辑')!.trigger('click')
    await flushPromises()
    await wrapper.find('#bfPrice').setValue('¥39.9')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    const patches = profilePatches()
    expect(patches).toHaveLength(2)
    expect(patches[1]!.headers['If-Match']).toBe('1')
    // 第二次也真的写进去了（stub 会校验 revision，失配就 409）
    expect((profilePatches()[1]!.body!.fields as Record<string, unknown>).price_amount).toBe('39.9')
    expect(wrapper.text()).not.toContain('产品级资料写入失败')

    wrapper.unmount()
  })

  it('别人刚改过（409）：品牌保存成功，但明说产品级没存进去', async () => {
    projectNodes = [project({ node_id: 'nod-proj-1', display_name: '春季上新', revision: '4' })]
    productProfileFields = { product_views: { views: 6 }, scenes: [] }
    profileRevision = '3'
    const wrapper = await openEdit()
    await flushPromises()

    // 打开后档案被别人推进到 rev=9，我们手里还是 3
    profileConflict = true
    await wrapper.find('#bfPrice').setValue('¥29.9')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    // 品牌那段不能因为产品级失败而谎报失败
    expect(wrapper.find('.bm-toast').text()).toBe('品牌已保存：春野茶')
    expect(wrapper.text()).toContain('产品级资料写入失败')

    wrapper.unmount()
  })

  it('新建品牌没有项目节点：不发产品档案请求', async () => {
    stubApi()
    const { wrapper } = await mountPage()

    await buttonByText(wrapper, '+ 新建品牌')!.trigger('click')
    await flushPromises()
    expect((wrapper.find('#bfPrice').element as HTMLInputElement).disabled).toBe(true)

    await wrapper.find('#bfName').setValue('星野咖啡')
    await wrapper.find('#bfTone').setValue('温柔')
    await wrapper.find('#bfAudience').setValue('通勤女性')
    await buttonByText(wrapper, '保存')!.trigger('click')
    await flushPromises()

    expect(profilePatches()).toHaveLength(0)
    expect(wrapper.find('.bm-toast').text()).toBe('品牌已保存：星野咖啡')

    wrapper.unmount()
  })
})
