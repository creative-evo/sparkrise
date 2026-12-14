/**
 * AD-008 运行摘要：只读计数的三态 + 「空 items ≠ 零告警」。
 *
 * 后端 MG-13 复用了 `Page<RuntimeSummary>` 形状但只有一条 platform 摘要。
 * 这里钉住两件事：正常渲染计数；`items` 为空时是「没拿到摘要」而不是
 * 「一切正常」（把空数组当 0 告警是最危险的那种沉默）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { VueQueryPlugin } from '@tanstack/vue-query'

import RuntimePage from '@/pages/runtime/RuntimePage.vue'
import { queryClient } from '@/app/providers/query'
import { useAdminSessionStore } from '@/app/providers/admin-session'

const SUMMARY = {
  scope: 'platform',
  alerts_by_severity: { warning: 2, critical: 1 },
  dead_letters_pending: 7,
  operations_by_status: { approved: 3, unknown: 1, executed: 12 },
  operations_expired_unreconciled: 4,
  runtime_guard: {
    version_no: 3,
    status: 'active',
    pause_new_work: true,
    pause_new_external_effects: false,
    blocked_action_count: 2,
  },
  observed_at: '2026-12-11T08:30:00+00:00',
}

function stubJson(body: unknown, status = 200) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'content-type': 'application/json' },
      }),
    ),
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
      capabilities: ['session.read', 'runtime.read'],
      permissionVersion: 1,
      csrfToken: 'tok',
      mfaWithinWindow: true,
    },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mountPage() {
  queryClient.clear()
  const wrapper = mount(RuntimePage, {
    global: { plugins: [pinia, [VueQueryPlugin, { queryClient }]] },
  })
  await flushPromises()
  return wrapper
}

describe('AD-008 运行摘要', () => {
  it('渲染计数、告警分级、guard 阻断与 unknown 提醒', async () => {
    stubJson({ items: [SUMMARY], next_cursor: null })
    const wrapper = await mountPage()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('待处理死信')
    })
    expect(wrapper.text()).toContain('7')
    expect(wrapper.text()).toContain('4')
    expect(wrapper.text()).toContain('critical：1')
    expect(wrapper.text()).toContain('warning：2')
    expect(wrapper.text()).toContain('已加阻断')
    // unknown 必须显式提醒，且不说可以重发
    expect(wrapper.text()).toContain('unknown')
    expect(wrapper.text()).toContain('不要重新发起')
    // 只读：没有任何重启/直接改 guard 的按钮；
    // 暂停只能走「申请」（MG-09 受审操作），所以有「申请暂停新动作」入口
    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(texts).not.toContain('重启')
    expect(texts).not.toContain('暂停')
    expect(texts).toContain('申请暂停新动作')
    wrapper.unmount()
  })

  it('items 为空时显示空态，而不是「零告警」', async () => {
    stubJson({ items: [], next_cursor: null })
    const wrapper = await mountPage()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('暂无可用的运行摘要')
    })
    expect(wrapper.text()).toContain('不是「零告警」')
    wrapper.unmount()
  })

  it('403 时显示权限原因与追踪号，可重试', async () => {
    stubJson(
      {
        error: 'E0003',
        message: '当前岗位无 runtime.read 能力',
        trace_id: 'tr-rt-1',
        data: { reason: 'AUTH_SCOPE_MISSING' },
      },
      403,
    )
    const wrapper = await mountPage()

    await vi.waitFor(() => {
      expect(wrapper.text()).toContain('当前平台岗位没有这项权限')
    })
    expect(wrapper.text()).toContain('tr-rt-1')
    expect(wrapper.findAll('button').some((b) => b.text() === '重试')).toBe(true)
    wrapper.unmount()
  })
})
