/**
 * AD-009~013 配置族：目录驱动、wired=false 明确不可编辑、document 基础校验。
 *
 * 三条断言对应这批的三条要求：
 * 1. `wired=false` 的 key 显示「未接线 · 不可编辑」且**没有**草稿入口
 *    （不能给一个点了才 503 的按钮）；
 * 2. `document` 非法 JSON 在本地就拦下（不发请求），且页面明说「不是 schema 校验」；
 * 3. 目录里缺 key 时明确列出，不静默少一块。
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import ConfigurationDomain from '@/features/manage-configuration/ConfigurationDomain.vue'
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

function catalogItem(overrides: Record<string, unknown>) {
  return {
    cfg_id: 'CFG-904',
    config_key: 'account.notification_templates',
    owner_code: 'account',
    object_kind: 'configuration',
    scope_kinds: ['platform', 'tenant'],
    draft_actions: ['create', 'edit', 'seal'],
    fields: ['templates'],
    schema_version: 'cfg.v1',
    approval: { apply_roles: ['platform_ops'], approve_roles: ['platform_admin'], dual_control: true },
    effect_mode: 'revision',
    phase: 'P0',
    wired: true,
    requires_binding_revision: true,
    finance_projection: false,
    ...overrides,
  }
}

const WIRED = catalogItem({ cfg_id: 'CFG-027', config_key: 'account.notification_templates', wired: true })
const NOT_WIRED = catalogItem({
  cfg_id: 'CFG-014',
  config_key: 'asset.retention_policy',
  owner_code: 'asset',
  draft_actions: ['create', 'edit', 'seal'],
  wired: false,
})

let posted: Array<Record<string, unknown>> = []
let postStatus = 200

function stubApi(items: unknown[]) {
  posted = []
  postStatus = 200
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      if (init.method === 'POST') {
        posted.push(JSON.parse(String(init.body)) as Record<string, unknown>)
        if (postStatus !== 200) {
          return new Response(
            JSON.stringify({ error: 'E0007', message: '未接线', trace_id: 'tr-x', data: { reason: 'NOT_IMPLEMENTED' } }),
            { status: postStatus, headers: { 'content-type': 'application/json' } },
          )
        }
        return new Response(
          JSON.stringify({
            config_key: 'account.notification_templates',
            owner_code: 'account',
            object_kind: 'configuration',
            scope_kind: 'platform',
            scope_key: 'platform',
            binding_revision: null,
            active_version_id: null,
            active_version_no: null,
            version_id: 'cv_1',
            version_no: 1,
            status: 'draft',
            document: null,
            document_redacted: false,
            document_hash: null,
            activated_at: null,
            operation_id: 'aop_1',
            versions: [],
            next_cursor: null,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }
      if (url.includes('/configuration-catalog')) {
        return new Response(JSON.stringify({ items, next_cursor: null }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (url.includes('/configuration-changes')) {
        return new Response(JSON.stringify({ items: [], next_cursor: null }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      // MG-15
      return new Response(
        JSON.stringify({
          config_key: 'account.notification_templates',
          owner_code: 'account',
          object_kind: 'configuration',
          scope_kind: 'platform',
          scope_key: 'platform',
          binding_revision: '3',
          active_version_id: 'cv_2',
          active_version_no: 2,
          version_id: null,
          version_no: null,
          status: 'active',
          document: { templates: [] },
          document_redacted: false,
          document_hash: null,
          activated_at: null,
          operation_id: null,
          versions: [
            {
              version_id: 'cv_2',
              version_no: 2,
              schema_version: 'cfg.v1',
              status: 'active',
              document_hash: null,
              sealed_at: null,
              activated_at: null,
              created_by_actor_type: null,
              created_by_actor_id: null,
              source_operation_id: null,
              created_at: '2026-12-01T00:00:00+00:00',
              revision: '4',
            },
          ],
          next_cursor: null,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
      )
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
      operatorId: 'op_ops',
      displayName: '运营甲',
      roles: ['platform_ops'],
      capabilities: ['session.read', 'configuration.read', 'operation.read'],
      permissionVersion: 1,
      csrfToken: 'tok',
      mfaWithinWindow: true,
    },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountDomain(keys: string[], items: unknown[]) {
  stubApi(items)
  queryClient.clear()
  const wrapper = mount(ConfigurationDomain, {
    props: { configKeys: keys },
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

describe('配置族（AD-009~013 共用主体）', () => {
  it('wired=false：标「未接线 · 不可编辑」，且不提供任何草稿/发布入口', async () => {
    const wrapper = await mountDomain(['asset.retention_policy'], [NOT_WIRED])
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('asset.retention_policy')
    })

    expect(wrapper.text()).toContain('未接线 · 不可编辑')
    expect(wrapper.text()).toContain('adapter 未接线')
    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(texts).not.toContain('新建草稿')
    expect(texts).not.toContain('预览并申请发布')
    wrapper.unmount()
  })

  it('wired=true：可打开版本、建草稿；document 非法 JSON 本地拦下（不发请求）', async () => {
    const wrapper = await mountDomain(['account.notification_templates'], [WIRED])
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('account.notification_templates')
    })
    expect(wrapper.text()).toContain('adapter 已接线')

    await wrapper.findAll('button').find((b) => b.text() === '查看版本')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('v2')
    })

    await wrapper.findAll('button').find((b) => b.text() === '新建草稿')?.trigger('click')
    await flushPromises()
    // 明确「不是 schema 校验」
    expect(wrapper.text()).toContain('不是 schema 校验')

    await wrapper.find('#cfg-doc').setValue('{ not json')
    await wrapper.findAll('button').find((b) => b.text() === '提交草稿')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(0)
    expect(wrapper.text()).toContain('JSON 解析失败')
    // 报错要能定位：`{ not json` 在第 1 行第 3 列出错（V8 给 position 或 line/column 都换算得到）
    expect(wrapper.text()).toMatch(/JSON 解析失败（第 1 行第 3 列）/)

    // 合法 JSON 才提交，且 document 是对象、action=create
    await wrapper.find('#cfg-doc').setValue('{"templates": [{"k": "v"}]}')
    await wrapper.findAll('button').find((b) => b.text() === '提交草稿')?.trigger('click')
    await flushPromises()

    expect(posted).toHaveLength(1)
    const body = posted[0] as {
      key: string
      scope: string
      action: string
      document: Record<string, unknown>
    }
    expect(body.key).toBe('account.notification_templates')
    expect(body.scope).toBe('platform')
    expect(body.action).toBe('create')
    expect(body.document).toEqual({ templates: [{ k: 'v' }] })
    wrapper.unmount()
  })

  it('document 无 schema：常驻提示「原样写入不做字段校验」、点名 owner，并把 fields 说成草稿参数（UE-cfg-03）', async () => {
    const wrapper = await mountDomain(['account.notification_templates'], [WIRED])
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('account.notification_templates')
    })

    // `fields` 是动作参数名，不是 document 内部字段——不能让「字段白名单」冒充 schema
    expect(wrapper.text()).toContain('草稿参数')
    expect(wrapper.text()).not.toContain('字段白名单')
    expect(wrapper.text()).toContain('UE-cfg-03')

    await wrapper.findAll('button').find((b) => b.text() === '查看版本')?.trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text() === '新建草稿')?.trigger('click')
    await flushPromises()

    // 常驻提示（不是 tooltip）：打开草稿框就贴在输入框上方，没有折叠也没有 hover 才出现
    const hint = wrapper.text()
    expect(hint).toContain('原样写入')
    expect(hint).toContain('不是 schema 校验')
    expect(hint).toContain('UE-cfg-03')
    // 出错时崩的是 owner 的运行时，得让人知道该找谁核对字段
    expect(wrapper.find('[data-owner]').attributes('data-owner')).toBe('account')
    expect(wrapper.find('.doc-owner').text()).toBe('account')
    wrapper.unmount()
  })

  it('document 的硬校验只有「是 JSON 对象」：数组 / 字符串 / 数字 / null 一律拦下且不发请求', async () => {
    const wrapper = await mountDomain(['account.notification_templates'], [WIRED])
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('account.notification_templates')
    })
    await wrapper.findAll('button').find((b) => b.text() === '查看版本')?.trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text() === '新建草稿')?.trigger('click')
    await flushPromises()

    for (const bad of ['[]', '[{"a": 1}]', '"str"', '123', 'null', 'true']) {
      await wrapper.find('#cfg-doc').setValue(bad)
      await wrapper.findAll('button').find((b) => b.text() === '提交草稿')?.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('document 必须是 JSON 对象（不是数组 / 标量 / null）')
    }
    // 六次都只是本地拦下，没有一个请求出去
    expect(posted).toHaveLength(0)

    // 空对象是合法对象（是否为「有用的对象」不归本页判断）
    await wrapper.find('#cfg-doc').setValue('{}')
    await wrapper.findAll('button').find((b) => b.text() === '提交草稿')?.trigger('click')
    await flushPromises()
    expect(posted).toHaveLength(1)
    expect((posted[0] as { document: unknown }).document).toEqual({})
    wrapper.unmount()
  })

  it('目录缺 key：明确列出未返回的 key，不静默少一块', async () => {
    const wrapper = await mountDomain(
      ['account.notification_templates', 'asset.upload_policy'],
      [WIRED],
    )
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('未被 MG-14 返回')
    })
    expect(wrapper.text()).toContain('asset.upload_policy')
    wrapper.unmount()
  })

  it('目录 403：显示权限原因（configuration.read 有岗位差异）', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            error: 'E0003',
            message: '当前岗位无 configuration.read 能力',
            trace_id: 'tr-cfg-403',
            data: { reason: 'AUTH_SCOPE_MISSING' },
          }),
          { status: 403, headers: { 'content-type': 'application/json' } },
        ),
      ),
    )
    queryClient.clear()
    const wrapper = mount(ConfigurationDomain, {
      props: { configKeys: ['account.notification_templates'] },
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('tr-cfg-403')
    })
    expect(wrapper.text()).toContain('没有这项权限')
    wrapper.unmount()
  })

  it('配置发布的原因码同样只收可打印 ASCII（不能漏在配置族）', async () => {
    const operations: Array<Record<string, unknown>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init: RequestInit) => {
        if (init.method === 'POST' && url.includes('/configuration-previews')) {
          return new Response(
            JSON.stringify({
              preview_token: 'pv_test',
              config_key: 'account.notification_templates',
              scope_key: 'tenant:t_1',
              risk_level: 'low',
              expires_at: '2026-12-11T08:40:00+00:00',
              impacts: [],
              blocked: false,
              blocked_reason: null,
            }),
            { status: 200, headers: { 'content-type': 'application/json' } },
          )
        }
        if (init.method === 'POST' && url.includes('/operations')) {
          operations.push(JSON.parse(String(init.body)) as Record<string, unknown>)
          return new Response(JSON.stringify({}), { status: 201 })
        }
        if (url.includes('/configuration-catalog')) {
          return new Response(JSON.stringify({ items: [WIRED], next_cursor: null }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          })
        }
        if (url.includes('/configuration-changes')) {
          return new Response(JSON.stringify({ items: [], next_cursor: null }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          })
        }
        return new Response(
          JSON.stringify({
            config_key: 'account.notification_templates',
            owner_code: 'account',
            object_kind: 'configuration',
            scope_kind: 'tenant',
            scope_key: 'tenant:t_1',
            binding_revision: '3',
            active_version_id: 'cv_2',
            active_version_no: 2,
            version_id: null,
            version_no: null,
            status: 'active',
            document: { templates: [] },
            document_redacted: false,
            document_hash: null,
            activated_at: null,
            operation_id: null,
            versions: [
              {
                version_id: 'cv_3',
                version_no: 3,
                schema_version: 'cfg.v1',
                status: 'draft',
                document_hash: null,
                sealed_at: null,
                activated_at: null,
                created_by_actor_type: null,
                created_by_actor_id: null,
                source_operation_id: null,
                created_at: '2026-12-02T00:00:00+00:00',
                revision: '5',
              },
            ],
            next_cursor: null,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }),
    )

    queryClient.clear()
    const wrapper = mount(ConfigurationDomain, {
      props: { configKeys: ['account.notification_templates'] },
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('account.notification_templates')
    })

    // 切到 tenant 作用域（target 的 tenant_id 必须真实可信，见卡片注释）
    await wrapper.find('[id="scope-account.notification_templates"]').setValue('tenant')
    await wrapper.find('[id="tenant-account.notification_templates"]').setValue('t_1')
    await wrapper.findAll('button').find((b) => b.text() === '查看版本')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('v3')
    })

    await wrapper.find('input[type="radio"]').setValue(true)
    await flushPromises()

    await wrapper.findAll('button').find((b) => b.text() === '预览并申请发布')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('预览凭证')
    })

    const reason = wrapper.find('#apply-reason_code')
    expect(reason.attributes('maxlength')).toBe('64')
    await reason.setValue('配置发布')
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(operations).toHaveLength(0)
    expect(wrapper.text()).toContain('只接受可打印 ASCII')
    wrapper.unmount()
  })

  it('租户作用域仍要求 tenant_id：没填就不给发布，填了 target 带 tenant_id', async () => {
    const operations: Array<Record<string, unknown>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init: RequestInit) => {
        if (init.method === 'POST' && url.includes('/configuration-previews')) {
          return new Response(
            JSON.stringify({
              preview_token: 'pv_tenant',
              config_key: 'account.notification_templates',
              scope_key: 'tenant:t_1',
              risk_level: 'low',
              expires_at: '2026-12-11T08:40:00+00:00',
              impacts: [],
              blocked: false,
              blocked_reason: null,
            }),
            { status: 200, headers: { 'content-type': 'application/json' } },
          )
        }
        if (init.method === 'POST' && url.includes('/operations')) {
          operations.push(JSON.parse(String(init.body)) as Record<string, unknown>)
          return new Response(JSON.stringify({ operation_id: 'aop_t' }), { status: 201 })
        }
        if (url.includes('/configuration-catalog')) {
          return new Response(JSON.stringify({ items: [WIRED], next_cursor: null }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          })
        }
        if (url.includes('/configuration-changes')) {
          return new Response(JSON.stringify({ items: [], next_cursor: null }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          })
        }
        return new Response(
          JSON.stringify({
            config_key: 'account.notification_templates',
            owner_code: 'account',
            object_kind: 'configuration',
            scope_kind: 'tenant',
            scope_key: 'tenant:t_1',
            binding_revision: '3',
            active_version_id: 'cv_2',
            active_version_no: 2,
            version_id: null,
            version_no: null,
            status: 'active',
            document: { templates: [] },
            document_redacted: false,
            document_hash: null,
            activated_at: null,
            operation_id: null,
            versions: [
              {
                version_id: 'cv_3',
                version_no: 3,
                schema_version: 'cfg.v1',
                status: 'draft',
                document_hash: null,
                sealed_at: null,
                activated_at: null,
                created_by_actor_type: null,
                created_by_actor_id: null,
                source_operation_id: null,
                created_at: '2026-12-02T00:00:00+00:00',
                revision: '5',
              },
            ],
            next_cursor: null,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }),
    )

    queryClient.clear()
    const wrapper = mount(ConfigurationDomain, {
      props: { configKeys: ['account.notification_templates'] },
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('account.notification_templates')
    })

    // 027 是双作用域：可选值来自 MG-14 的 scope_kinds，不硬编码
    const scopeSelect = wrapper.find('[id="scope-account.notification_templates"]')
    expect(scopeSelect.findAll('option').map((o) => o.attributes('value'))).toEqual([
      'platform',
      'tenant',
    ])

    await wrapper.findAll('button').find((b) => b.text() === '查看版本')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('v3')
    })

    // 切到租户作用域但不填租户：版本区整体不渲染，发布入口根本不存在
    // （不能靠「解禁」把保护一起丢掉）
    await scopeSelect.setValue('tenant')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('租户作用域需要填写租户 ID')
    })
    expect(wrapper.findAll('button').map((b) => b.text())).not.toContain('预览并申请发布')
    // 换作用域后已选版本被清空，不会带着平台作用域的版本号去发 tenant 的发布
    expect(wrapper.find('input[type="radio"]').exists()).toBe(false)

    // 填上租户后放行，且 target 必须带 tenant_id
    await wrapper.find('[id="tenant-account.notification_templates"]').setValue('t_1')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('v3')
    })
    await wrapper.find('input[type="radio"]').setValue(true)
    await flushPromises()

    const publish = wrapper.findAll('button').find((b) => b.text() === '预览并申请发布')
    expect(publish?.attributes('disabled')).toBeUndefined()
    await publish?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('预览凭证')
    })

    await wrapper.find('#apply-reason_code').setValue('CFG_PUBLISH')
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(operations).toHaveLength(1)
    const body = operations[0] as { target: Record<string, unknown> }
    expect(body.target).toEqual({
      resource_type: 'configuration',
      resource_id: 'cv_3',
      config_key: 'account.notification_templates',
      scope: 'tenant',
      tenant_id: 't_1',
    })
    wrapper.unmount()
  })

  it('平台作用域发布：request target 不带 tenant_id（契约：平台对象省略）', async () => {
    const operations: Array<Record<string, unknown>> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init: RequestInit) => {
        if (init.method === 'POST' && url.includes('/configuration-previews')) {
          return new Response(
            JSON.stringify({
              preview_token: 'pv_platform',
              config_key: 'account.site_profile',
              scope_key: 'platform',
              risk_level: 'low',
              expires_at: '2026-12-11T08:40:00+00:00',
              impacts: [],
              blocked: false,
              blocked_reason: null,
            }),
            { status: 200, headers: { 'content-type': 'application/json' } },
          )
        }
        if (init.method === 'POST' && url.includes('/operations')) {
          operations.push(JSON.parse(String(init.body)) as Record<string, unknown>)
          return new Response(JSON.stringify({ operation_id: 'aop_p' }), { status: 201 })
        }
        if (url.includes('/configuration-catalog')) {
          return new Response(
            JSON.stringify({
              items: [catalogItem({ cfg_id: 'CFG-028', config_key: 'account.site_profile', scope_kinds: ['platform'], wired: true })],
              next_cursor: null,
            }),
            { status: 200, headers: { 'content-type': 'application/json' } },
          )
        }
        if (url.includes('/configuration-changes')) {
          return new Response(JSON.stringify({ items: [], next_cursor: null }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          })
        }
        return new Response(
          JSON.stringify({
            config_key: 'account.site_profile',
            owner_code: 'account',
            object_kind: 'configuration',
            scope_kind: 'platform',
            scope_key: 'platform',
            binding_revision: '9',
            active_version_id: 'cv_1',
            active_version_no: 1,
            version_id: null,
            version_no: null,
            status: 'active',
            document: { site: {} },
            document_redacted: false,
            document_hash: null,
            activated_at: null,
            operation_id: null,
            versions: [
              {
                version_id: 'cv_2',
                version_no: 2,
                schema_version: 'cfg.v1',
                status: 'draft',
                document_hash: null,
                sealed_at: null,
                activated_at: null,
                created_by_actor_type: null,
                created_by_actor_id: null,
                source_operation_id: null,
                created_at: '2026-12-02T00:00:00+00:00',
                revision: '8',
              },
            ],
            next_cursor: null,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }),
    )

    queryClient.clear()
    const wrapper = mount(ConfigurationDomain, {
      props: { configKeys: ['account.site_profile'] },
      global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
    })
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('account.site_profile')
    })

    await wrapper.findAll('button').find((b) => b.text() === '查看版本')?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('v2')
    })
    await wrapper.find('input[type="radio"]').setValue(true)
    await flushPromises()

    // 平台作用域不再禁用（后端 b5807ee 按 scope 豁免 tenant_id）
    const publish = wrapper.findAll('button').find((b) => b.text() === '预览并申请发布')
    expect(publish?.attributes('disabled')).toBeUndefined()

    await publish?.trigger('click')
    await flushPromises()
    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('预览凭证')
    })

    await wrapper.find('#apply-reason_code').setValue('CFG_PUBLISH')
    await wrapper.findAll('button').find((b) => b.text() === '提交申请')?.trigger('click')
    await flushPromises()

    expect(operations).toHaveLength(1)
    const body = operations[0] as { target: Record<string, unknown>; parameters: Record<string, unknown> }
    expect(body.target).toEqual({
      resource_type: 'configuration',
      resource_id: 'cv_2',
      config_key: 'account.site_profile',
      scope: 'platform',
    })
    // 平台对象不塞 tenant_id（多塞会让 request_hash 绑定无关租户）
    expect('tenant_id' in body.target).toBe(false)
    expect(body.parameters.preview_token).toBe('pv_platform')
    wrapper.unmount()
  })
})
