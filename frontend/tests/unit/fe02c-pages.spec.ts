/**
 * FE-02C 的契约级单测：只测「错一次后果重」的三处判定，不测渲染镜像。
 *
 * 1. 知识：声明「有权使用」却无证据时，客户端必须先拦住（`AS-17` 版权声明需验证）
 * 2. 数字人：`auth_expire` 过期必须被判成过期（`AS-19` 必填且有时效）
 * 3. 模型：503 `E0011/POLICY_MISSING` 必须说「未配置」而不是「系统故障」
 * 4. 游标：`next_cursor === null` 必须等于「没有下一页」
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { VueQueryPlugin } from '@tanstack/vue-query'

import { ApiError } from '@/shared/api/errors'
import { queryClient } from '@/app/providers/query'
import {
  emptyKnowledgeDraft,
  nextPageCursor as knowledgeNextCursor,
  toKnowledgeCreateRequest,
  validateKnowledgeDraft,
} from '@/pages/knowledge/knowledgeRules'
import {
  authExpiryState,
  emptyAvatarDraft,
  nextPageCursor as avatarNextCursor,
  toIsoWithTimezone,
  validateAvatarDraft,
} from '@/pages/avatars/avatarRules'
import {
  MODEL_OPTIONS_MESSAGE,
  classifyModelOptionsError,
  nextPageCursor as modelNextCursor,
} from '@/pages/models/modelState'

vi.mock('@/app/providers/http', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), request: vi.fn(), delete: vi.fn() },
  ENDPOINTS: {},
  configureApiClient: vi.fn(),
}))

describe('知识：许可必须可验证', () => {
  it('声明 cleared 却没填证据对象 → 客户端拦下，不发请求', () => {
    const draft = {
      ...emptyKnowledgeDraft(),
      business_node_id: 'node-1',
      title: '品牌手册',
      content: '正文',
      rights_status: 'cleared' as const,
    }
    const errors = validateKnowledgeDraft(draft)
    expect(errors.license_evidence_object_id).toContain('许可证据')
  })

  it('未选许可状态也算不合格；补齐证据后通过', () => {
    const base = {
      ...emptyKnowledgeDraft(),
      business_node_id: 'node-1',
      title: '品牌手册',
      content: '正文',
    }
    expect(validateKnowledgeDraft(base).rights_status).toBeDefined()

    const cleared = {
      ...base,
      rights_status: 'cleared' as const,
      license_evidence_object_id: 'obj-9',
    }
    expect(validateKnowledgeDraft(cleared)).toEqual({})
    // 请求体里没有 source_revision（版本号由服务端递增）
    expect(toKnowledgeCreateRequest(cleared)).not.toHaveProperty('source_revision')
  })
})

describe('数字人：授权到期必须被识别', () => {
  const now = new Date('2026-12-11T00:00:00Z')

  it('已过期 / 临期 / 有效三种判定', () => {
    expect(authExpiryState('2026-12-01T00:00:00Z', now).level).toBe('expired')
    expect(authExpiryState('2026-12-20T00:00:00Z', now).level).toBe('expiring')
    expect(authExpiryState('2028-01-01T00:00:00Z', now).level).toBe('valid')
    expect(authExpiryState('2026-12-01T00:00:00Z', now).label).toContain('已过期')
  })

  it('到期时间必填且必须晚于当前时间；本地时间转成带时区 ISO', () => {
    const draft = { ...emptyAvatarDraft(), business_node_id: 'node-1', avatar_name: '小美' }
    expect(validateAvatarDraft(draft, now).auth_expire_local).toContain('必须填写')

    const past = { ...draft, auth_expire_local: '2026-01-01T10:00' }
    expect(validateAvatarDraft(past, now).auth_expire_local).toContain('晚于')

    const iso = toIsoWithTimezone('2027-06-01T10:00')
    expect(iso).not.toBeNull()
    expect(iso?.endsWith('Z')).toBe(true)
  })
})

describe('模型：503 不是「系统故障」', () => {
  it('E0011 + POLICY_MISSING → 未配置', () => {
    const error = new ApiError({
      kind: 'http',
      httpStatus: 503,
      code: 'E0011',
      data: { reason: 'POLICY_MISSING' },
    })
    expect(classifyModelOptionsError(error)).toBe('policy_missing')
    expect(MODEL_OPTIONS_MESSAGE.policy_missing.title).toContain('未配置')
    // 措辞必须把「未配置」和「故障」区分开，不能只说「出错了」
    expect(MODEL_OPTIONS_MESSAGE.policy_missing.description).toContain('不是系统故障')
    expect(MODEL_OPTIONS_MESSAGE.fault.title).not.toContain('未配置')
  })

  it('E0007（任何 reason）→ 依赖未就绪，不是「未配置」也不是「故障」', () => {
    // AS-21 的 E0007 只可能来自「端口/DB 没装配好」，后端现在带 DEPENDENCY_TIMEOUT；
    // 曾经用过的 NOT_IMPLEMENTED 已不再产生，但同一个错误码必须落在同一分支，
    // 否则运维会被指去配策略（POLICY_MISSING 分支）而不是查进程装配。
    for (const reason of ['DEPENDENCY_TIMEOUT', 'POLICY_MISSING', 'NOT_IMPLEMENTED']) {
      const unavailable = new ApiError({
        kind: 'http',
        httpStatus: 503,
        code: 'E0007',
        data: { reason },
      })
      expect(classifyModelOptionsError(unavailable), reason).toBe('catalog_unavailable')
    }
    // 文案不能把「依赖没起来」说成「没有模型」
    expect(MODEL_OPTIONS_MESSAGE.catalog_unavailable.description).toContain('不是「没有模型」')

    const internal = new ApiError({ kind: 'http', httpStatus: 500, code: 'E0006' })
    expect(classifyModelOptionsError(internal)).toBe('fault')
    expect(classifyModelOptionsError(null)).toBeNull()
  })
})

describe('游标：next_cursor 为 null 即没有下一页', () => {
  it('三个页面都按 next_cursor 直接判断，不解析、不构造', () => {
    for (const fn of [knowledgeNextCursor, avatarNextCursor, modelNextCursor]) {
      expect(fn({ items: [], next_cursor: null })).toBeUndefined()
      expect(fn({ items: [], next_cursor: 'abc' })).toBe('abc')
    }
  })
})

describe('数字人页：过期授权在列表上显眼提示', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    // jsdom 的 <dialog> 没有 close/showModal 实现，组件卸载时会调到，
    // 补最小实现（只影响测试环境，不改产品代码）
    const proto = window.HTMLDialogElement?.prototype as
      | (HTMLDialogElement & { close?: () => void })
      | undefined
    if (proto && typeof proto.close !== 'function') {
      proto.close = function close(this: HTMLDialogElement) {
        this.open = false
      }
    }
  })

  it('渲染红色告警条并整行标红', async () => {
    const { api } = await import('@/app/providers/http')
    const session = (await import('@/app/providers/session')).useSessionStore()
    session.libraryId = 'lib-1'
    session.capabilities = ['asset_manage']

    vi.mocked(api.get).mockImplementation(async (path: string) => {
      if (path.includes('business-nodes')) {
        return { items: [], next_cursor: null } as never
      }
      return {
        items: [
          {
            avatar_id: 'av-1',
            library_id: 'lib-1',
            business_node_id: 'node-1',
            avatar_name: '小美',
            params: {},
            params_schema_version: 'v1',
            params_hash: null,
            auth_expire: '2020-01-01T00:00:00Z',
            channels: [],
            copyright: null,
            status: 'active',
            rights_status: 'cleared',
            license_evidence_object_id: 'obj-1',
            revision: '1',
            created_at: '2020-01-01T00:00:00Z',
            updated_at: '2020-01-01T00:00:00Z',
          },
        ],
        next_cursor: null,
      } as never
    })

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })
    await router.push('/')
    await router.isReady()

    const { default: AvatarsPage } = await import('@/pages/avatars/AvatarsPage.vue')
    const wrapper = mount(AvatarsPage, {
      global: {
        plugins: [router, [VueQueryPlugin, { queryClient }]],
      },
    })
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('肖像授权已过期')
    })
    expect(wrapper.find('.sr-banner--danger').exists()).toBe(true)
    expect(wrapper.find('.avatars__row--expired').exists()).toBe(true)
    wrapper.unmount()
  })
})
