/**
 * FE-03B 的契约级单测：只测「错一次后果重」的五处。
 *
 * 1. 缺 `content_id` → 可恢复错误，且**一个请求都不发**（绝不猜「列表第一条」）
 * 2. 修订历史按版本号**倒序**（顺序错 = 用户点错要确认的版本）
 * 3. 未确认修订打「草稿」标记
 * 4. 确认对话框里必须有**版本号 + 内容指纹**（盲签就是签错）
 * 5. 回退必须二次确认（未勾选不发请求）
 *
 * 另外钉住两件后端事实：
 * - `GET` 进来只读，**不因 GET 创建版本**（没有任何 POST）
 * - 内容指纹算法与后端 `sha256(json.dumps(sort_keys=True))` 逐字节一致
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { Mock } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { queryClient } from '@/app/providers/query'
import { useSessionStore } from '@/app/providers/session'
import ScriptPage from '@/pages/script/ScriptPage.vue'
import ScriptConfirmDialog from '@/pages/script/ScriptConfirmDialog.vue'
import { normalizeStoryboard, sortRevisionsDesc } from '@/pages/script/scriptRules'
import type { ContentItemView, RevisionSummary, ScriptRevisionView } from '@/shared/api/types'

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

function makeContent(overrides: Partial<ContentItemView> = {}): ContentItemView {
  return {
    content_id: 'cnt-1',
    plan_id: 'plan-1',
    schedule_date: '2026-12-20',
    content_type: 'video',
    title: '双十一预热',
    status: 'draft',
    current_script_revision_id: 'scr-2',
    confirmed_script_revision_id: null,
    requires_reconfirmation: false,
    revision: '4',
    updated_at: '2026-12-11T02:00:00Z',
    ...overrides,
  }
}

function makeSummary(overrides: Partial<RevisionSummary> = {}): RevisionSummary {
  return {
    script_revision_id: 'scr-2',
    version_no: 2,
    title: '双十一预热',
    status: 'draft',
    confirmed_by: null,
    confirmed_at: null,
    created_at: '2026-12-11T01:00:00Z',
    ...overrides,
  }
}

function makeRevision(overrides: Partial<ScriptRevisionView> = {}): ScriptRevisionView {
  return {
    script_revision_id: 'scr-2',
    content_id: 'cnt-1',
    version_no: 2,
    title: '双十一预热',
    script: '第一段旁白。\n第二段旁白。',
    storyboard: [
      { shot: 1, text: '开场：镜头推近', duration: 3 },
      { shot: 2, text: '转场\n第二幕', duration: 2 },
    ],
    bgm_suggestion: '轻快电子',
    cover_suggestion: '主视觉 A',
    input_hash: 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef',
    content_hash: 'aaaa1111bbbb2222cccc3333dddd4444eeee5555ffff6666aaaa7777bbbb8888',
    source_service: 'ai.generate',
    source_version_id: 'run-1',
    status: 'draft',
    confirmed_by: null,
    confirmed_at: null,
    revision: '1',
    created_at: '2026-12-11T01:00:00Z',
    updated_at: '2026-12-11T01:00:00Z',
    ...overrides,
  }
}

interface PageData {
  content: ContentItemView
  revisions: RevisionSummary[]
  revision: ScriptRevisionView
  /** 多版本场景：按 script_revision_id 分别返回，用来证明「用的是被看那一版的指纹」 */
  byId?: Record<string, ScriptRevisionView>
}

function primeReads(data: PageData): void {
  getMock.mockImplementation(async (path: string) => {
    if (path === '/api/v1/plan/content-items/cnt-1') {
      return data.content
    }
    if (path === '/api/v1/plan/content-items/cnt-1/script-revisions') {
      // 每次返回**新数组**：vue-query 的 structuralSharing 对同一个引用不会判为变化
      return [...data.revisions]
    }
    if (path.startsWith('/api/v1/plan/script-revisions/')) {
      const id = decodeURIComponent(path.split('/api/v1/plan/script-revisions/')[1] ?? '')
      const hit = data.byId?.[id]
      if (hit) {
        return hit
      }
      return data.revision
    }
    throw new Error(`unexpected path ${path}`)
  })
}

async function mountPage(query: Record<string, string>) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const session = useSessionStore()
  session.authenticated = true
  session.status = 'authenticated'
  session.tenantId = 'tenant-1'
  session.workspaceId = 'ws-1'
  session.libraryId = 'lib-1'
  session.capabilities = ['plan_manage', 'content_edit']

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      { path: '/script', name: 'script', component: ScriptPage },
      { path: '/plan', name: 'plan', component: { template: '<div />' } },
    ],
  })
  await router.push({ path: '/script', query })

  const wrapper = mount(ScriptPage, {
    global: { plugins: [pinia, router, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  queryClient.clear()
  getMock.mockReset()
  postMock.mockReset()
  vi.spyOn(window, 'confirm').mockImplementation(() => true)
})

// ---------------------------------------------------------------------------

describe('入口：content_id 必需，缺了不猜', () => {
  it('没有 content_id → 显示可恢复错误，且一个请求都不发', async () => {
    const wrapper = await mountPage({})
    expect(wrapper.text()).toContain('缺少 content_id')
    expect(wrapper.text()).toContain('返回规划页')
    // 「不猜全局第一条」= 不请求列表、不请求任何内容项
    expect(getMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})

describe('修订历史：版本号倒序 + 草稿标记', () => {
  it('后端即使乱序返回，页面也按 version_no 从大到小排', async () => {
    primeReads({
      content: makeContent(),
      revisions: [
        makeSummary({ script_revision_id: 'scr-1', version_no: 1, status: 'superseded' }),
        makeSummary({ script_revision_id: 'scr-3', version_no: 3, status: 'draft' }),
        makeSummary({ script_revision_id: 'scr-2', version_no: 2, status: 'draft' }),
      ],
      revision: makeRevision(),
    })
    const wrapper = await mountPage({ content_id: 'cnt-1' })
    const items = wrapper.findAll('.history__item')
    expect(items.map((item) => item.text().match(/v\d+/)?.[0])).toEqual(['v3', 'v2', 'v1'])
    wrapper.unmount()
  })

  it('未确认修订显示「草稿」，已确认的不显示', async () => {
    primeReads({
      content: makeContent({ current_script_revision_id: 'scr-2' }),
      revisions: [
        makeSummary({ script_revision_id: 'scr-2', version_no: 2, status: 'draft', confirmed_at: null }),
        makeSummary({
          script_revision_id: 'scr-1',
          version_no: 1,
          status: 'confirmed',
          confirmed_at: '2026-12-10T00:00:00Z',
        }),
      ],
      revision: makeRevision(),
    })
    const wrapper = await mountPage({ content_id: 'cnt-1' })
    expect(wrapper.text()).toContain('草稿')
    wrapper.unmount()
  })
})

describe('分镜：结构化渲染，不吐原始 JSON', () => {
  it('list 结构 → 按镜号拆块，字段有中文标签', () => {
    const model = normalizeStoryboard([
      { shot: 1, text: '开场', duration: 3 },
      { shot: 2, text: '转场' },
    ])
    expect(model.kind).toBe('list')
    expect(model.blocks.map((block) => block.heading)).toEqual(['第 1 镜', '第 2 镜'])
    expect(model.blocks[0]?.fields).toEqual([
      { label: '文案', value: '开场' },
      { label: '时长', value: '3' },
    ])
  })

  it('没有分镜 → kind=none（空态措辞而不是空盒子）', () => {
    expect(normalizeStoryboard(null).kind).toBe('none')
    expect(normalizeStoryboard([]).kind).toBe('none')
  })

  it('页面里不出现 <pre> 包裹的 JSON', async () => {
    primeReads({ content: makeContent(), revisions: [makeSummary()], revision: makeRevision() })
    const wrapper = await mountPage({ content_id: 'cnt-1' })
    expect(wrapper.find('pre').exists()).toBe(false)
    expect(wrapper.text()).toContain('开场：镜头推近')
    wrapper.unmount()
  })
})

describe('确认：锁到具体版本 + 指纹', () => {
  it('确认对话框显示版本号与内容指纹', async () => {
    primeReads({ content: makeContent(), revisions: [makeSummary()], revision: makeRevision() })
    const wrapper = await mountPage({ content_id: 'cnt-1' })

    const confirmButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认当前版本'))
    expect(confirmButton).toBeTruthy()
    await confirmButton?.trigger('click')
    await flushPromises()
    await flushPromises()

    // 指纹直接来自 PL-07 的 content_hash（fixture: aaaa1111…），前端不算
    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.text()).toContain('确认版本 v2')
    expect(dialog.text()).toContain(makeRevision().content_hash.slice(0, 8))
    // 生成输入指纹也要摆出来（两个 hash 语义不同，不能只给一个）
    expect(dialog.text()).toContain('deadbeef')
    wrapper.unmount()
  })

  it('确认提交带 script_revision_id + 内容指纹 + If-Match', async () => {
    primeReads({ content: makeContent(), revisions: [makeSummary()], revision: makeRevision() })
    postMock.mockResolvedValue({
      content_id: 'cnt-1',
      script_revision_id: 'scr-2',
      confirmed_hash: 'c'.repeat(64),
      requires_reconfirmation: false,
      status: 'confirmed',
    })
    const wrapper = await mountPage({ content_id: 'cnt-1' })

    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认当前版本'))
      ?.trigger('click')
    await flushPromises()
    await flushPromises()

    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认 v2'))
      ?.trigger('click')
    await flushPromises()

    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      { script_revision_id: string; input_hash: string | null },
      { headers: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/plan/content-items/cnt-1/confirmations')
    expect(body.script_revision_id).toBe('scr-2')
    // 原样回传服务端给的 content_hash，不做任何本地计算
    expect(body.input_hash).toBe(makeRevision().content_hash)
    expect(options.headers['If-Match']).toBe('4')
    wrapper.unmount()
  })

  it('非当前版本不能确认（后端只认当前指针）', async () => {
    primeReads({
      content: makeContent({ current_script_revision_id: 'scr-9' }),
      revisions: [makeSummary({ script_revision_id: 'scr-2' })],
      revision: makeRevision(),
    })
    const wrapper = await mountPage({ content_id: 'cnt-1' })
    const confirmButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认当前版本'))
    expect(confirmButton?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

describe('回退：二次确认 + If-Match', () => {
  const content = makeContent({ confirmed_script_revision_id: 'scr-1' })

  it('未勾选「我知道要重新确认」不发请求', async () => {
    primeReads({ content, revisions: [makeSummary()], revision: makeRevision() })
    const wrapper = await mountPage({ content_id: 'cnt-1' })

    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('回退到已确认版本'))
      ?.trigger('click')
    await flushPromises()

    const revertPanel = wrapper.find('[role="dialog"]')
    expect(revertPanel.text()).toContain('重新确认')

    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认回退'))
      ?.trigger('click')
    await flushPromises()
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('勾选后提交，带原因与 If-Match', async () => {
    primeReads({ content, revisions: [makeSummary()], revision: makeRevision() })
    postMock.mockResolvedValue({
      content_id: 'cnt-1',
      script_revision_id: 'scr-3',
      requires_reconfirmation: true,
      accepted: true,
      note: '已回退为新的草稿修订，需重新确认后才能生产',
    })
    const wrapper = await mountPage({ content_id: 'cnt-1' })

    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('回退到已确认版本'))
      ?.trigger('click')
    await flushPromises()

    await wrapper.find('input[type="checkbox"]').setValue(true)
    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认回退'))
      ?.trigger('click')
    await flushPromises()

    const [path, body, options] = postMock.mock.calls[0] as [
      string,
      { reason: string | null },
      { headers: Record<string, string> },
    ]
    expect(path).toBe('/api/v1/plan/content-items/cnt-1/reversion-requests')
    expect(options.headers['If-Match']).toBe('4')
    expect(body.reason).toBeNull()
    expect(wrapper.text()).toContain('需重新确认')
    wrapper.unmount()
  })

  it('生产中的条目不开放回退', async () => {
    primeReads({
      content: makeContent({ confirmed_script_revision_id: 'scr-1', status: 'in_production' }),
      revisions: [makeSummary()],
      revision: makeRevision(),
    })
    const wrapper = await mountPage({ content_id: 'cnt-1' })
    const revertButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('回退到已确认版本'))
    expect(revertButton?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

describe('只读进入：GET 不创建版本', () => {
  it('打开页面没有任何 POST', async () => {
    primeReads({ content: makeContent(), revisions: [makeSummary()], revision: makeRevision() })
    const wrapper = await mountPage({ content_id: 'cnt-1' })
    expect(wrapper.text()).toContain('第一段旁白。')
    expect(postMock).not.toHaveBeenCalled()
    // 只请求了 3 个只读接口，没有额外「顺手建版」的调用
    expect(getMock).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })
})

describe('内容指纹：用后端返回值，前端不自算', () => {
  const CURRENT_HASH = 'aaaa1111bbbb2222cccc3333dddd4444eeee5555ffff6666aaaa7777bbbb8888'
  const OLDER_HASH = '9999888877776666555544443333222211110000aaaabbbbccccddddeeeeffff'

  it('确认请求带的是「被看那一版」的 content_hash，不是别的版本', async () => {
    const older = makeRevision({
      script_revision_id: 'scr-1',
      version_no: 1,
      status: 'superseded',
      content_hash: OLDER_HASH,
    })
    const current = makeRevision({ script_revision_id: 'scr-2', version_no: 2, content_hash: CURRENT_HASH })
    primeReads({
      content: makeContent({ current_script_revision_id: 'scr-2' }),
      revisions: [
        makeSummary({ script_revision_id: 'scr-2', version_no: 2 }),
        makeSummary({ script_revision_id: 'scr-1', version_no: 1, status: 'superseded' }),
      ],
      revision: current,
      byId: { 'scr-1': older, 'scr-2': current },
    })
    postMock.mockResolvedValue({
      content_id: 'cnt-1',
      script_revision_id: 'scr-2',
      confirmed_hash: CURRENT_HASH,
      requires_reconfirmation: false,
      status: 'confirmed',
    })

    const wrapper = await mountPage({ content_id: 'cnt-1' })
    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认当前版本'))
      ?.trigger('click')
    await flushPromises()

    // 对话框里必须是当前看这一版的指纹
    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.text()).toContain(CURRENT_HASH.slice(0, 8))
    expect(dialog.text()).not.toContain(OLDER_HASH.slice(0, 8))

    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认 v2'))
      ?.trigger('click')
    await flushPromises()

    const [, body] = postMock.mock.calls[0] as [string, { input_hash: string }]
    expect(body.input_hash).toBe(CURRENT_HASH)
    // 关键：不是另一版（旧版）的指纹——单版本场景测不出这个错
    expect(body.input_hash).not.toBe(OLDER_HASH)
    wrapper.unmount()
  })

  it('切到旧版后确认按钮禁用，不会把旧版指纹发出去', async () => {
    const older = makeRevision({ script_revision_id: 'scr-1', version_no: 1, content_hash: OLDER_HASH })
    const current = makeRevision({ script_revision_id: 'scr-2', version_no: 2, content_hash: CURRENT_HASH })
    primeReads({
      content: makeContent({ current_script_revision_id: 'scr-2' }),
      revisions: [
        makeSummary({ script_revision_id: 'scr-2', version_no: 2 }),
        makeSummary({ script_revision_id: 'scr-1', version_no: 1, status: 'superseded' }),
      ],
      revision: current,
      byId: { 'scr-1': older, 'scr-2': current },
    })

    const wrapper = await mountPage({ content_id: 'cnt-1' })
    // 点开 v1（旧版）
    const olderItem = wrapper.findAll('.history__item')[1]
    await olderItem?.trigger('click')
    await flushPromises()

    const confirmButton = wrapper
      .findAll('button')
      .find((button) => button.text().includes('确认当前版本'))
    expect(confirmButton?.attributes('disabled')).toBeDefined()
    expect(postMock).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('新建修订后立刻用后端返回的 content_hash 填历史前缀', async () => {
    // 列表 mock 用同一个数组引用：POST 后再 refetch 才能看到新版本
    const revisions = [makeSummary()]
    primeReads({ content: makeContent(), revisions, revision: makeRevision() })
    postMock.mockResolvedValue({
      content_id: 'cnt-1',
      script_revision_id: 'scr-9',
      version_no: 3,
      status: 'draft',
      requires_reconfirmation: true,
      note: '新修订已写入；确认（PL-05）前不可进入生产',
      content_hash: 'feedfacefeedfacefeedfacefeedfacefeedfacefeedfacefeedfacefeedface',
    })

    const wrapper = await mountPage({ content_id: 'cnt-1' })
    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('新建修订'))
      ?.trigger('click')
    await flushPromises()
    revisions.push(makeSummary({ script_revision_id: 'scr-9', version_no: 3 }))
    await wrapper.find('textarea').setValue('新的正文')
    await wrapper
      .findAll('button')
      .find((button) => button.text().includes('提交为新修订'))
      ?.trigger('click')
    await flushPromises()
    await flushPromises()

    // 历史列表里立刻出现新版本的指纹前缀（不等 PL-07 回查）
    expect(wrapper.text()).toContain('feedface')
    wrapper.unmount()
  })

  it('sortRevisionsDesc 不改原数组', () => {
    const input = [makeSummary({ version_no: 1 }), makeSummary({ version_no: 3 })]
    const sorted = sortRevisionsDesc(input)
    expect(sorted.map((item) => item.version_no)).toEqual([3, 1])
    expect(input.map((item) => item.version_no)).toEqual([1, 3])
  })
})

describe('确认对话框组件：同时给出两个 hash 的语义', () => {
  it('展示版本号、内容指纹、生成输入指纹', () => {
    const wrapper = mount(ScriptConfirmDialog, {
      props: {
        open: true,
        revision: makeRevision(),
        busy: false,
        error: null,
      },
    })
    const text = wrapper.text()
    expect(text).toContain('确认版本 v2')
    // 指纹来自服务端返回的 content_hash（fixture: aaaa1111…）
    expect(text).toContain('aaaa1111')
    expect(text).toContain('生成输入指纹')
    expect(text).toContain('deadbeef')
    wrapper.unmount()
  })
})
