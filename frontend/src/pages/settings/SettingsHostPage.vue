<script setup lang="ts">
/**
 * P-021 设置（`23` §3：**可深链设置 overlay，关闭恢复来源路径**）。
 *
 * ## 为什么是 overlay 而不是普通页面
 *
 * 设置是从「任何页面」临时打开的上下文面板：用户在编辑脚本时想看一眼会话
 * 到期、去看看点数，看完要回到**原来那一页**，不是被弹回主页。所以：
 * - 它是 URL 可深链的（`/settings` 能被复制、刷新、被别的页面 `?from=` 指过来）
 * - 关闭时 `router.push(from)`，`from` 取 `?from=`，其次 `history.state.back`，
 *   最后才兜底 `/home`。回主页会让用户丢掉正在做的事情（这是 §3 那句
 *   「关闭恢复来源路径」要防的）。
 *
 * ## 不伪造设置项
 *
 * 后端 account 模块**没有**偏好/通知设置接口（只有 `notifications` 列表读、
 * `password-changes`、`points-accounts`）。所以这里只做三件有数据支撑的事：
 * 展示已核验账号范围、展示积分账户（`GET /points-accounts`）、给出已有页面入口。
 * 加几个假开关（主题/语言）看起来「更完整」，但保存不了，属于欺骗。
 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useSessionStore } from '@/app/providers/session'
import { useContextStore } from '@/app/providers/context'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError } from '@/shared/api/errors'
import { CAPABILITY } from '@/shared/api/types'
import type { PointsAccountView } from '@/shared/api/types'
import { humanizeUntil } from '@/shared/lib/dates'
import { sanitizeReturnTo } from '@/shared/lib/validation'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const POINTS_PATH = '/api/v1/account/points-accounts'

type Tab = 'account' | 'points'

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const context = useContextStore()

const open = ref(true)
const loggingOut = ref(false)

/**
 * 来源路径：深链时由打开方用 `?from=` 带上；栈内打开时用浏览器历史的上一项。
 * 两者都要过 `sanitizeReturnTo`（同源相对路径白名单），否则 `?from=https://evil`
 * 会把「关闭设置」变成一次开放重定向。
 */
const from = computed(() => {
  const queryFrom = typeof route.query.from === 'string' ? route.query.from : ''
  if (queryFrom) {
    return sanitizeReturnTo(queryFrom)
  }
  const back = (window.history.state as { back?: unknown } | null)?.back
  if (typeof back === 'string' && back) {
    return sanitizeReturnTo(back)
  }
  return '/home'
})

const tab = computed<Tab>(() => (route.query.tab === 'points' ? 'points' : 'account'))

function switchTab(next: Tab): void {
  void router.replace({ query: { ...route.query, tab: next === 'account' ? undefined : next } })
}

function close(): void {
  open.value = false
  void router.push(from.value)
}

onBeforeUnmount(() => {
  open.value = false
})

const can = (capability: string) => session.hasCapability(capability)

const entries = computed(() =>
  [
    { to: '/models', label: '模型目录', capability: CAPABILITY.ASSET_MANAGE },
    { to: '/brands', label: '品牌档案', capability: CAPABILITY.BRAND_PROFILE },
    // 以下四条此前全站无入口：页面与接口都正常，但主导航只有 7 项，
    // 用户只能手输 URL 才到得了。放在「设置」次级入口里而不是加进主导航——
    // 主导航是高频主流程，保留 7 项；这些是资源管理类页面。
    // 能力码按 `03` §1.1：知识来源/数字人属 asset_manage，成品属 content_edit，爆款属 content_edit。
    { to: '/libraries', label: '素材库管理', capability: CAPABILITY.ASSET_MANAGE },
    { to: '/knowledge', label: '知识来源', capability: CAPABILITY.ASSET_MANAGE },
    { to: '/avatars', label: '数字人', capability: CAPABILITY.ASSET_MANAGE },
    { to: '/products', label: '成品管理', capability: CAPABILITY.CONTENT_EDIT },
    { to: '/viral', label: '爆款拆解', capability: CAPABILITY.CONTENT_EDIT },
    { to: '/agent', label: 'AI 对话', capability: CAPABILITY.CONVERSATION_USE },
    { to: '/data', label: '数据洞察', capability: CAPABILITY.DATA_VIEW_EXPORT },
  ].filter((item) => can(item.capability)),
)

const pointsQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'account', 'points-accounts')),
  queryFn: ({ signal }) => api.get<PointsAccountView[]>(POINTS_PATH, { signal }),
  enabled: computed(() => tab.value === 'points' && session.authenticated),
})

const points = computed(() => pointsQuery.data.value ?? [])
const pointsError = computed(() =>
  pointsQuery.error.value instanceof ApiError ? pointsQuery.error.value : null,
)

async function handleLogout(): Promise<void> {
  loggingOut.value = true
  try {
    await session.logout()
    context.invalidate()
    open.value = false
    await router.replace({ path: '/login' })
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <Dialog :open="open" title="设置" @update:open="(value) => !value && close()">
    <div class="settings">
      <nav class="settings__tabs" aria-label="设置分类">
        <button
          type="button"
          class="settings__tab"
          :class="{ 'is-active': tab === 'account' }"
          :aria-current="tab === 'account' ? 'page' : undefined"
          @click="switchTab('account')"
        >
          账号
        </button>
        <button
          type="button"
          class="settings__tab"
          :class="{ 'is-active': tab === 'points' }"
          :aria-current="tab === 'points' ? 'page' : undefined"
          @click="switchTab('points')"
        >
          点数
        </button>
      </nav>

      <section v-if="tab === 'account'" class="sr-stack">
        <dl class="sr-dl">
          <dt>账号</dt>
          <dd>
            {{ session.displayName || session.accountName || '—' }}
            <code>{{ session.accountId || '未登录' }}</code>
          </dd>
          <dt>租户</dt>
          <dd>{{ session.tenantName || '—' }} <code>{{ session.tenantId || '未选择' }}</code></dd>
          <dt>工作空间</dt>
          <dd><code>{{ session.workspaceId || '未选择' }}</code></dd>
          <dt>素材库</dt>
          <dd><code>{{ session.libraryId || '未选择' }}</code></dd>
          <dt>能力项</dt>
          <dd>{{ session.capabilities.length }} 项</dd>
          <dt>角色</dt>
          <dd class="sr-muted">{{ session.roles.length ? session.roles.join('、') : '—' }}（仅展示）</dd>
          <dt>会话到期</dt>
          <dd>剩余 {{ humanizeUntil(session.sessionExpiresAt) }}</dd>
        </dl>

        <p v-if="session.writeCredentialsMissing" class="sr-banner sr-banner--warning" role="alert">
          写操作凭证只随登录下发一次，当前只能浏览。需要提交时请重新登录。
        </p>

        <div v-if="entries.length" class="sr-row">
          <RouterLink v-for="item in entries" :key="item.to" class="sr-link" :to="item.to">
            {{ item.label }}
          </RouterLink>
        </div>

        <p class="sr-muted settings__note">
          后端暂未提供偏好设置接口，本页只展示已核验的账号范围与入口。
        </p>

        <Button variant="danger" :loading="loggingOut" @click="handleLogout">退出登录</Button>
      </section>

      <section v-else class="sr-stack">
        <States v-if="pointsQuery.isPending.value" kind="loading" />
        <States
          v-else-if="pointsError"
          kind="error"
          :title="pointsError.message"
          :description="`error=${pointsError.code}${pointsError.reason ? ` / reason=${pointsError.reason}` : ''}`"
          :trace-id="pointsError.traceId"
          retryable
          @retry="pointsQuery.refetch()"
        />
        <States
          v-else-if="points.length === 0"
          kind="empty"
          title="当前范围没有积分账户"
          description="积分账户由平台开通，展示的是服务端核验过的余额。"
        />
        <table v-else class="settings__table">
          <thead>
            <tr>
              <th scope="col">范围</th>
              <th scope="col">总额</th>
              <th scope="col">已冻结</th>
              <th scope="col">可用</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in points" :key="item.points_account_id">
              <td>{{ item.scope_kind }} <code>{{ item.scope_key }}</code></td>
              <td>{{ item.total_points }}</td>
              <td>{{ item.reserved_points }}</td>
              <td>{{ item.available_points }}</td>
            </tr>
          </tbody>
        </table>
        <p class="sr-muted settings__note">
          可用 = 总额 − 已冻结，由服务端计算；充值/调额请走租户管理员，本页不提交任何写请求。
        </p>
      </section>
    </div>

    <template #footer>
      <Button @click="close">关闭</Button>
    </template>
  </Dialog>
</template>

<style scoped>
.settings__tabs {
  display: flex;
  gap: var(--sr-space-1);
  border-bottom: 1px solid var(--sr-color-border);
  margin-bottom: var(--sr-space-3);
}

.settings__tab {
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  padding: var(--sr-space-1) var(--sr-space-2);
  cursor: pointer;
  color: var(--sr-color-text-muted);
  font-size: 14px;
}

.settings__tab.is-active {
  color: var(--sr-color-text);
  border-bottom-color: var(--sr-color-primary);
}

.settings__note {
  font-size: 12px;
}

.settings__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.settings__table th,
.settings__table td {
  text-align: left;
  padding: var(--sr-space-1) var(--sr-space-2);
  border-bottom: 1px solid var(--sr-color-border);
}
</style>
