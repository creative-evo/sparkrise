<script setup lang="ts">
/**
 * AD-007 审计页（MG-07）。
 *
 * ## 只展示最小脱敏字段
 *
 * 后端 `AuditSummary` 刻意不含 `actor_id` / IP / `target_id` / metadata / 正文
 * （`admin_routes.py` 注释）。页面同样不「补」任何字段：不显示「谁做的」，
 * 只显示动作、决策、安全码与追踪号——要看人，走受权的 operator 详情，
 * 而不是在列表里顺手泄露。
 *
 * ## 时间窗口与游标
 *
 * `31` §18.3：默认最近 24h、单次 ≤31 天。窗口超限后端 422，前端先拦一次
 * （只做提示，不代替后端校验）；改过滤条件时**自动从第一页重取**——
 * 游标里带过滤指纹，继续用旧游标会被后端判 `CURSOR_EXPIRED`。
 */
import { computed, ref } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import type { AuditSummary, Page } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const PAGE_SIZE = 20
const MAX_WINDOW_MS = 31 * 24 * 60 * 60 * 1000

const session = useAdminSessionStore()

/** `datetime-local` 的本地时间 → ISO（UTC）。 */
function localInputToIso(value: string): string | undefined {
  if (!value) {
    return undefined
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString()
}

function toLocalInput(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`
}

const now = new Date()
const fromInput = ref(toLocalInput(new Date(now.getTime() - 24 * 60 * 60 * 1000)))
const toInput = ref(toLocalInput(now))

const targetTenantId = ref('')
const actionFilter = ref('')
const decisionFilter = ref('')
const traceIdFilter = ref('')

const fromIso = computed(() => localInputToIso(fromInput.value))
const toIso = computed(() => localInputToIso(toInput.value))

/** 窗口校验：只给用户提示并阻止明显无效的查询（后端仍会独立校验）。 */
const windowIssue = computed<string | null>(() => {
  if (!fromIso.value || !toIso.value) {
    return '请填写完整的时间区间'
  }
  const from = new Date(fromIso.value).getTime()
  const to = new Date(toIso.value).getTime()
  if (to <= from) {
    return '结束时间必须晚于开始时间'
  }
  if (to - from > MAX_WINDOW_MS) {
    return '单次审计查询不得超过 31 天，请缩小时间区间'
  }
  return null
})

const auditQuery = useInfiniteQuery({
  // 过滤条件进 key：条件一变就是全新的第一页（不会拿旧游标续页）
  queryKey: computed(() =>
    adminQueryKey(
      session.state.operatorId,
      'audit-events',
      fromIso.value,
      toIso.value,
      targetTenantId.value,
      actionFilter.value,
      decisionFilter.value,
      traceIdFilter.value,
    ),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<AuditSummary>>(ENDPOINTS.auditEvents, {
      query: {
        from: fromIso.value,
        to: toIso.value,
        target_tenant_id: targetTenantId.value,
        action: actionFilter.value,
        decision: decisionFilter.value,
        trace_id: traceIdFilter.value,
        limit: PAGE_SIZE,
        cursor: pageParam,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated && windowIssue.value === null),
})

const events = computed(() =>
  (auditQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)
const auditError = computed(() => {
  const value = auditQuery.error.value
  return value instanceof ApiError ? value : null
})

function formatTime(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

/** 快捷区间：最近 1 小时 / 24 小时 / 7 天（单次上限 31 天）。 */
function setWindow(hours: number) {
  const end = new Date()
  fromInput.value = toLocalInput(new Date(end.getTime() - hours * 60 * 60 * 1000))
  toInput.value = toLocalInput(end)
}

const DECISION_CLASS: Record<string, string> = {
  allow: 'sr-tag--status-executed',
  deny: 'sr-tag--status-failed',
  error: 'sr-tag--status-unknown',
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>审计</h1>
      <p class="sr-muted">
        MG-07 最小脱敏审计：只显示动作、决策、安全码、追踪号与关联对象标识；
        不显示操作者身份、IP 或正文。
      </p>
    </header>

    <section class="sr-card" aria-labelledby="audit-filter-title">
      <h2 id="audit-filter-title" class="sr-card__title">查询条件</h2>

      <div class="sr-toolbar">
        <div class="sr-field">
          <label class="sr-field__label" for="audit-from">开始（UTC 闭区间）</label>
          <input id="audit-from" v-model="fromInput" type="datetime-local" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="audit-to">结束（UTC 开区间）</label>
          <input id="audit-to" v-model="toInput" type="datetime-local" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="audit-tenant">目标租户（可选）</label>
          <input id="audit-tenant" v-model="targetTenantId" class="sr-input" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="audit-action">动作（可选）</label>
          <input id="audit-action" v-model="actionFilter" class="sr-input" placeholder="如 tenant.suspend" />
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="audit-decision">决策</label>
          <select id="audit-decision" v-model="decisionFilter" class="sr-select">
            <option value="">全部</option>
            <option value="allow">allow</option>
            <option value="deny">deny</option>
            <option value="error">error</option>
          </select>
        </div>
        <div class="sr-field">
          <label class="sr-field__label" for="audit-trace">追踪号（可选）</label>
          <input id="audit-trace" v-model="traceIdFilter" class="sr-input" />
        </div>
      </div>

      <div class="sr-row" style="margin-top: var(--sr-space-3)">
        <Button @click="setWindow(1)">最近 1 小时</Button>
        <Button @click="setWindow(24)">最近 24 小时</Button>
        <Button @click="setWindow(24 * 7)">最近 7 天</Button>
        <Button
          variant="primary"
          :disabled="windowIssue !== null"
          :disabled-reason="windowIssue ?? undefined"
          @click="auditQuery.refetch()"
        >
          查询
        </Button>
      </div>

      <p v-if="windowIssue" class="sr-banner sr-banner--warning" role="status">{{ windowIssue }}</p>
    </section>

    <States v-if="auditQuery.isPending.value" kind="loading" title="正在加载审计事件…" />

    <States
      v-else-if="auditError"
      kind="error"
      :title="describeAdminError(auditError)"
      :description="`error=${auditError.code}${auditError.reason ? ` / reason=${auditError.reason}` : ''}`"
      :trace-id="auditError.traceId"
      retryable
      @retry="auditQuery.refetch()"
    />

    <States
      v-else-if="events.length === 0"
      kind="empty"
      title="该区间没有审计事件"
      description="审计只包含当前岗位可见的已注册动作；换区间或放宽过滤再试。"
    />

    <div v-else class="sr-stack">
      <div class="sr-table-wrap">
        <table class="sr-table">
          <caption class="sr-visually-hidden">审计事件列表</caption>
          <thead>
            <tr>
              <th scope="col">时间</th>
              <th scope="col">动作</th>
              <th scope="col">决策</th>
              <th scope="col">安全码</th>
              <th scope="col">归属</th>
              <th scope="col">目标租户</th>
              <th scope="col">操作号</th>
              <th scope="col">追踪号</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="event in events" :key="event.audit_event_id">
              <td>{{ formatTime(event.time) }}</td>
              <td class="sr-mono">{{ event.action }}</td>
              <td>
                <span class="sr-tag" :class="DECISION_CLASS[event.decision] ?? ''">{{ event.decision }}</span>
              </td>
              <td class="sr-mono">{{ event.safe_code }}</td>
              <td>{{ event.owner }}</td>
              <td class="sr-mono">{{ event.target_tenant_id ?? '—' }}</td>
              <td class="sr-mono">{{ event.operation_id ?? '—' }}</td>
              <td class="sr-mono">{{ event.trace_id }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="auditQuery.hasNextPage.value" class="sr-row">
        <Button
          :loading="auditQuery.isFetchingNextPage.value"
          @click="auditQuery.fetchNextPage()"
        >
          加载更多
        </Button>
      </div>
      <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
    </div>
  </div>
</template>
