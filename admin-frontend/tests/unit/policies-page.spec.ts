/**
 * AD-003 权益与价格：版本列表 + 元数据对照 + 两种申请。
 *
 * 重点钉住「诚实」：
 * 1. MG-06 没有策略体 → 对照只比元数据，页面必须**说明缺什么**，
 *    不能把「无正文」渲染成「无差异」；
 * 2. 激活的 `expected_revision` 来自行数据且只读（不可手改 CAS 版本号）；
 * 3. 草稿申请把 JSON 解析成对象提交，不是字符串。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import PoliciesPage from '@/pages/policies/PoliciesPage.vue'
import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'

beforeAll(() => {
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  proto.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

function policy(id: string, versionNo: number, status: string, revision = '2') {
  return {
    policy_id: id,
    policy_key: 'feature_access',
    scope_key: 'platform',
    catalog_scope: 'platform',
    version_no: versionNo,
    schema_version: 'feature-access.v1',
    status,
    activated_at: status === 'active' ? '2026-12-01T00:00:00+00:00' : null,
    created_at: '2026-11-20T00:00:00+00:00',
    revision,
  }
}

const V1 = policy('pol_1', 1, 'retired')
const V2 = policy('pol_2', 2, 'active', '3')
const V3 = policy('pol_3', 3, 'draft', '1')

let posted: Array<Record<string, unknown>> = []

function stubApi() {
  posted = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      if (init.method === 'POST') {
        posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        return new Response(
          JSON.stringify({
            operation_id: 'aop_policy',
            status: 'pending_approval',
            action_key: 'policy.create_draft',
            target: { resource_type: 'business_policy' },
            requester_operator_id: 'op_1',
            approver_operator_id: null,
            approval_required: false,
            request_hash: 'h',
            expires_at: '2026-12-11T09:00:00+00:00',
            approved_at: null,
            executed_at: null,
            revision: '1',
            error_code: null,
            result_summary: null,
            created_at: '2026-12-11T08:00:00+00:00',
            actions: {
              can_approve: false,
              can_reject: false,
              can_execute: false,
              can_refresh_approval: false,
            },
            safe_reasons: [],
          }),
          { status: 201, headers: { 'content-type': 'application/json' } },
        )
      }
      if (url.includes('/configurations/')) {
        return new Response(
          JSON.stringify({
            config_key: 'account.feature_access',
            owner_code: 'account',
            object_kind: 'business_policy',
            scope_kind: 'platform',
            scope_key: 'platform',
            binding_revision: null,
            active_version_id: 'pol_2',
            active_version_no: 2,
            version_id: null,
            version_no: null,
            status: 'active',
            document: { viral_enabled: true },
            document_redacted: false,
            document_hash: null,
            activated_at: '2026-12-01T00:00:00+00:00',
            operation_id: null,
            versions: [],
            next_cursor: null,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({ items: [V3, V2, V1], next_cursor: null }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }),
  )
}

let pinia: ReturnType<typeof createPinia>

beforeEach(() => {
  pinia = createPinia()
  setActivePinia(pinia)
  useAdminSessionStore().$patch({
    status: 'authenticated',
    state: {
      authenticated: true,
      operatorId: 'op_1',
      displayName: '运营甲',
      roles: ['platform_ops'],
      capabilities: ['session.read', 'policy.read', 'operation.read'],
      permissionVersion: 1,
      csrfToken: 'tok',
      mfaWithinWindow: true,
    },
  })
  stubApi()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountPage() {
  queryClient.clear()
  const wrapper = mount(PoliciesPage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  await vi.waitFor(() => {
    expect(wrapper.text()).toContain('pol_1')
  })
  return wrapper
}

describe('AD-003 权益与价格', () => {
  it('列出三版并标出状态；生效版不能再次申请激活', async () => {
    const wrapper = await mountPage()
    expect(wrapper.text()).toContain('v1')
    expect(wrapper.text()).toContain('v2')
    expect(wrapper.text()).toContain('active')

    const rows = wrapper.findAll('tbody tr')
    const activeRow = rows.find((row) => row.text().includes('active') && row.text().includes('pol_2'))
    const activateButton = activeRow
      ?.findAll('button')
      .find((button) => button.text() === '申请激活')
    expect(activateButton?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('版本对照只比元数据，并明确说明策略体不可得', async () => {
    const wrapper = await mountPage()

    const rows = wrapper.findAll('tbody tr')
    const rowV1 = rows.find((row) => row.text().includes('pol_1'))
    const rowV2 = rows.find((row) => row.text().includes('pol_2'))
    await rowV1?.findAll('button').find((b) => b.text() === '设为 A')?.trigger('click')
    await rowV2?.findAll('button').find((b) => b.text() === '设为 B')?.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('版本对照')
    expect(wrapper.text()).toContain('策略体')
    expect(wrapper.text()).toContain('正文差异需后端提供策略体')
    // 差异行高亮：v1 与 v2 的「版本号」不同
    expect(wrapper.findAll('tr.is-diff').length).toBeGreaterThan(0)
    // 生效版正文来自 MG-15，渲染为只读 JSON
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('viral_enabled')
    })
    wrapper.unmount()
  })

  it('激活申请：expected_revision 来自行数据且只读', async () => {
    const wrapper = await mountPage()

    const rows = wrapper.findAll('tbody tr')
    const draftRow = rows.find((row) => row.text().includes('pol_3'))
    await draftRow?.findAll('button').find((b) => b.text() === '申请激活')?.trigger('click')
    await flushPromises()

    const revisionInput = wrapper.find('#apply-expected_revision')
    expect((revisionInput.element as HTMLInputElement).value).toBe('1')
    expect(revisionInput.attributes('readonly')).toBeDefined()
    expect(wrapper.text()).toContain('preview_token')
    wrapper.unmount()
  })

  it('新建草稿：JSON 策略体解析成对象提交（不是字符串）', async () => {
    const wrapper = await mountPage()

    await wrapper.findAll('button').find((b) => b.text() === '申请新建草稿')?.trigger('click')
    await flushPromises()

    await wrapper.find('#apply-document').setValue('{"viral_enabled": false}')
    await wrapper.find('#apply-reason_code').setValue('CFG_CHANGE')
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      action_key: string
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.action_key).toBe('policy.create_draft')
    // 平台级对象：business_policy，新建动作不带 resource_id
    expect(body.target).toEqual({ resource_type: 'business_policy' })
    expect(body.parameters).toEqual({
      document: { viral_enabled: false },
      reason_code: 'CFG_CHANGE',
    })
    wrapper.unmount()
  })
})
