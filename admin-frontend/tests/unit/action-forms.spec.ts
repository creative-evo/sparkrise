/**
 * 三个动作表单（`operator.*` / `model_visibility.request_change` /
 * `safety.pause_new_actions`）的关键行为。
 *
 * 钉的五件事都是「错了会真的出事」的地方：
 * 1. 岗位只能多选（自由输入一个 `platform_root` 就是提权）；
 * 2. 模型可见性只能三选一（第四个值不存在，也不该能打出来）；
 * 3. 暂停申请三项都不选时**提交按钮禁用**（前端先拦，后端仍会 422）；
 * 4. 只勾一个 `pause_*` 时，payload 里只有那一个字段，**不出现 false**
 *    （发 false 等于把「不暂停」写进一条暂停记录）；
 * 5. `blocked_actions` 只列管理端动作，并如实写出「拦不到客户侧」的缺口。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import OperatorsPage from '@/pages/operators/OperatorsPage.vue'
import AiConfigPage from '@/pages/ai/AiConfigPage.vue'
import RuntimePage from '@/pages/runtime/RuntimePage.vue'
import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'
import {
  CONSOLE_ACTIONS,
  MODEL_VISIBILITY_STATUSES,
  PLATFORM_ROLE_CODES,
} from '@/shared/contracts/console-catalog'

beforeAll(() => {
  // jsdom 没有 <dialog> 的 showModal/close
  const proto = HTMLDialogElement.prototype as unknown as Record<string, unknown>
  proto.showModal ??= function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  proto.close ??= function close(this: HTMLDialogElement) {
    this.removeAttribute('open')
  }
})

const OPERATOR = {
  operator_id: 'op_9',
  display_name: '运营乙',
  role_codes: ['platform_ops'],
  status: 'active',
  permission_version: '4',
  last_login_at: '2026-12-10T09:00:00+00:00',
  created_at: '2026-11-01T00:00:00+00:00',
}

const RUNTIME_SUMMARY = {
  scope: 'platform',
  alerts_by_severity: { warning: 1 },
  dead_letters_pending: 0,
  operations_by_status: { executed: 2 },
  operations_expired_unreconciled: 0,
  runtime_guard: {
    version_no: 3,
    status: 'active',
    pause_new_work: false,
    pause_new_external_effects: false,
    blocked_action_count: 0,
  },
  observed_at: '2026-12-11T08:30:00+00:00',
}

/** MG-15：account.runtime_guard 当前生效版本，revision 是 expected_revision 的唯一来源。 */
const GUARD_CONFIG = {
  config_key: 'account.runtime_guard',
  owner_code: 'account',
  object_kind: 'configuration',
  scope_kind: 'platform',
  scope_key: 'platform',
  binding_revision: '5',
  active_version_id: 'cv_9',
  active_version_no: 9,
  version_id: 'cv_9',
  version_no: 9,
  status: 'active',
  document: null,
  document_redacted: true,
  document_hash: 'h',
  activated_at: '2026-12-01T00:00:00+00:00',
  operation_id: null,
  versions: [
    {
      version_id: 'cv_9',
      version_no: 9,
      schema_version: 'runtime-guard.v1',
      status: 'active',
      document_hash: 'h',
      sealed_at: null,
      activated_at: '2026-12-01T00:00:00+00:00',
      created_by_actor_type: 'operator',
      created_by_actor_id: 'op_1',
      source_operation_id: null,
      created_at: '2026-12-01T00:00:00+00:00',
      revision: '7',
    },
  ],
  next_cursor: null,
}

let posted: Array<Record<string, unknown>> = []

function ok(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

function stubApi() {
  posted = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      const method = init?.method ?? 'GET'
      if (method === 'POST') {
        posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        return new Response(
          JSON.stringify({
            operation_id: 'aop_1',
            action_key: 'x',
            target: { resource_type: 'x' },
            requester_operator_id: 'op_1',
            approver_operator_id: null,
            approval_required: true,
            request_hash: 'h',
            expires_at: '2026-12-11T09:00:00+00:00',
            approved_at: null,
            executed_at: null,
            status: 'pending_approval',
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
        return ok(GUARD_CONFIG)
      }
      if (url.includes('/runtime-summary')) {
        return ok({ items: [RUNTIME_SUMMARY], next_cursor: null })
      }
      if (url.includes('/configuration-catalog')) {
        return ok({ items: [], next_cursor: null })
      }
      if (url.includes('/operators')) {
        return ok({ items: [OPERATOR], next_cursor: null })
      }
      return ok({ items: [], next_cursor: null })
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
      displayName: '管理员',
      roles: ['platform_admin'],
      capabilities: [
        'session.read',
        'operator.read',
        'runtime.read',
        'configuration.read',
        'operation.read',
      ],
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

async function mountPage(component: unknown) {
  queryClient.clear()
  const wrapper = mount(component as never, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find((button) => button.text() === text)
}

describe('operator.bind：岗位是多选，不能自由输入', () => {
  it('role_codes 渲染成复选框组（四岗位），没有可打字的输入框', async () => {
    const wrapper = await mountPage(OperatorsPage)
    await vi.waitFor(() => expect(wrapper.text()).toContain('op_9'))

    await buttonByText(wrapper, '申请绑定平台身份')?.trigger('click')
    await flushPromises()

    // 没有文本输入：自由输入一个未注册岗位就能打穿闸门
    expect(wrapper.find('#apply-role_codes').exists()).toBe(false)

    const roleBoxes = PLATFORM_ROLE_CODES.map((code) =>
      wrapper.find(`#apply-role_codes-${code}`),
    )
    for (const box of roleBoxes) {
      expect(box.exists()).toBe(true)
      expect(box.attributes('type')).toBe('checkbox')
      expect(box.attributes('value')).toBeDefined()
    }
    // 页面上说明「岗位变更需第二人审批」（MG-11）
    expect(wrapper.text()).toContain('另一位不同的人员')
    expect(wrapper.text()).toContain('最高权限岗位')
    wrapper.unmount()
  })

  it('选中两个岗位后提交的是数组，而不是逗号拼接的字符串', async () => {
    const wrapper = await mountPage(OperatorsPage)
    await vi.waitFor(() => expect(wrapper.text()).toContain('op_9'))

    await buttonByText(wrapper, '申请绑定平台身份')?.trigger('click')
    await flushPromises()

    await wrapper.find('#apply-issuer').setValue('https://idp.example.com')
    await wrapper.find('#apply-subject').setValue('sub_123')
    await wrapper.find('#apply-display_name').setValue('运营乙')
    await wrapper.find('#apply-reason_code').setValue('ROLE_CHANGE')
    await wrapper.find('#apply-role_codes-platform_ops').setValue(true)
    await wrapper.find('#apply-role_codes-platform_auditor').setValue(true)
    await buttonByText(wrapper, '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      action_key: string
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.action_key).toBe('operator.bind')
    // 新建动作：resource_id 必须省略
    expect(body.target).toEqual({ resource_type: 'platform_operator' })
    expect(body.parameters.role_codes).toEqual(['platform_ops', 'platform_auditor'])
    // 未填的可选 evidence_ref 不出现在 payload 里
    expect('evidence_ref' in body.parameters).toBe(false)
    wrapper.unmount()
  })

  it('operator.set_roles 因 MG-04 无行 revision 而明确阻断（不许手填 CAS 版本）', async () => {
    const wrapper = await mountPage(OperatorsPage)
    await vi.waitFor(() => expect(wrapper.text()).toContain('op_9'))

    await buttonByText(wrapper, '申请变更岗位')?.trigger('click')
    await flushPromises()

    // 阻断文案必须给出口：缺哪个字段、谁补、补完解除（UE-mg04-01）
    expect(wrapper.text()).toContain('缺 HTTP 契约字段')
    expect(wrapper.text()).toContain('revision')
    expect(wrapper.text()).toContain('后端补')
    expect(buttonByText(wrapper, '提交申请')?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})

describe('model_visibility：三选一 radio', () => {
  it('只有三个目标状态可选，没有可输入非法值的文本框', async () => {
    const wrapper = await mountPage(AiConfigPage)
    await vi.waitFor(() => expect(wrapper.text()).toContain('模型可见性变更'))

    await buttonByText(wrapper, '申请模型可见性变更')?.trigger('click')
    await flushPromises()

    const radios = wrapper.findAll('input[type="radio"]')
    expect(radios).toHaveLength(MODEL_VISIBILITY_STATUSES.length)
    expect(radios.map((radio) => radio.attributes('value'))).toEqual([
      ...MODEL_VISIBILITY_STATUSES,
    ])
    // 没有自由文本入口：第四个状态打不出来
    expect(wrapper.find('#apply-requested_status').exists()).toBe(false)

    // 三项都带语义说明（active/disabled/retired 差别决定客户能不能看到模型）
    expect(wrapper.text()).toContain('对客户可见')
    expect(wrapper.text()).toContain('不可见但保留配置')
    expect(wrapper.text()).toContain('退役')
    // 退役是否可恢复：契约未定，页面不许编
    expect(wrapper.text()).toContain('本页不假设可恢复')
    wrapper.unmount()
  })

  it('tenant_id 必须落在 target 上：parameters 里出现 tenant_id 就是静默 422', async () => {
    const wrapper = await mountPage(AiConfigPage)
    await vi.waitFor(() => expect(wrapper.text()).toContain('模型可见性变更'))

    await buttonByText(wrapper, '申请模型可见性变更')?.trigger('click')
    await flushPromises()

    await wrapper.find('#apply-tenant_id').setValue('tnt_1')
    await wrapper.find('#apply-model_version_id').setValue('mv_9')
    await wrapper.find('#apply-expected_revision').setValue('3')
    await wrapper.find('#apply-preview_token').setValue('pv_abc')
    await wrapper.find('#apply-reason_code').setValue('MODEL_VISIBILITY')
    await wrapper.find('#apply-requested_status-disabled').setValue()
    await buttonByText(wrapper, '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      action_key: string
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.action_key).toBe('model_visibility.request_change')
    // 反向契约：resource_type=model_version 没有 tenant 豁免（admin_operations
    // 的 tenant_exempt 不含 model_version），所以 tenant_id 只能走 target；
    // 若有人把它挪进 parameters，后端 extra=forbid 会静默 422。
    expect(body.target.resource_type).toBe('model_version')
    expect(body.target.resource_id).toBe('mv_9')
    expect(typeof body.target.tenant_id).toBe('string')
    expect(body.target.tenant_id).toBe('tnt_1')
    expect('tenant_id' in body.parameters).toBe(false)
    expect(body.parameters).toEqual({
      expected_revision: '3',
      requested_status: 'disabled',
      preview_token: 'pv_abc',
      reason_code: 'MODEL_VISIBILITY',
    })
    wrapper.unmount()
  })
})

describe('safety.pause_new_actions：空暂停拦在前端', () => {
  async function openPause() {
    const wrapper = await mountPage(RuntimePage)
    await vi.waitFor(() => expect(wrapper.text()).toContain('暂停新动作（申请）'))
    await buttonByText(wrapper, '申请暂停新动作')?.trigger('click')
    await flushPromises()
    return wrapper
  }

  it('三项都不选时提交按钮禁用，并说明至少要一项', async () => {
    const wrapper = await openPause()

    // expected_revision 只读预填自 MG-15 当前生效版本
    const revision = wrapper.find('#apply-expected_revision')
    expect((revision.element as HTMLInputElement).value).toBe('7')
    expect(revision.attributes('readonly')).toBeDefined()

    expect(wrapper.text()).toContain('至少要用上其中一项')
    expect(buttonByText(wrapper, '提交申请')?.attributes('disabled')).toBeDefined()

    // 勾一个 pause_* 后放行
    await wrapper.find('#apply-pause_new_work').setValue(true)
    await flushPromises()
    expect(buttonByText(wrapper, '提交申请')?.attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('只勾一个 pause_* 时 payload 只有那一个字段，不出现 false', async () => {
    const wrapper = await openPause()

    await wrapper.find('#apply-pause_new_work').setValue(true)
    await wrapper.find('#apply-reason_code').setValue('SAFETY_PAUSE')
    await flushPromises()
    await buttonByText(wrapper, '提交申请')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      target: Record<string, unknown>
      parameters: Record<string, unknown>
    }
    expect(body.target).toEqual({
      resource_type: 'configuration',
      resource_id: 'cv_9',
      config_key: 'account.runtime_guard',
      scope: 'platform',
    })
    // 只出现「勾上的那一个 + 原因码 + 只读版本号」：
    // 另一个 pause_* 与 blocked_actions 都不出现，更没有 false
    expect(body.parameters).toEqual({
      expected_revision: '7',
      pause_new_work: true,
      reason_code: 'SAFETY_PAUSE',
    })
    expect('pause_new_external_effects' in body.parameters).toBe(false)
    expect('blocked_actions' in body.parameters).toBe(false)
    expect(Object.values(body.parameters)).not.toContain(false)
    wrapper.unmount()
  })

  it('blocked_actions 只列管理端动作键，并说明拦不到客户侧（UE-perm-02）', async () => {
    const wrapper = await openPause()

    const blockedBoxes = CONSOLE_ACTIONS.map((key) =>
      wrapper.find(`[id="apply-blocked_actions-${key}"]`),
    )
    expect(blockedBoxes.filter((box) => box.exists())).toHaveLength(CONSOLE_ACTIONS.length)
    expect(CONSOLE_ACTIONS).toContain('tenant.create')
    expect(CONSOLE_ACTIONS).toContain('safety.pause_new_actions')

    expect(wrapper.text()).toContain('管理端已注册的 21 个动作键')
    expect(wrapper.text()).toContain('UE-perm-02')
    expect(wrapper.text()).toContain('拦不到客户侧行为')
    wrapper.unmount()
  })
})
