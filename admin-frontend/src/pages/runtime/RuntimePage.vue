<script setup lang="ts">
/**
 * AD-008 运行摘要（MG-13）。
 *
 * ## 只有计数，没有任何变更入口
 *
 * `27` §14.1：`runtime.read` 是 A/O/R，「不改 guard、不触发重启」。
 * 后端返回的就是 `{alerts_by_severity, dead_letters_pending, operations_by_status,
 * operations_expired_unreconciled, runtime_guard}` 一组计数——没有任意 SQL、
 * 内部 URL、原文或密钥。本页**不补**「一键重启」之类的按钮：接口不存在，
 * 画出来就是假按钮。
 *
 * ## 为什么接口是 Page 但只取第一条
 *
 * MG-13 复用集合形状（`Page<RuntimeSummary>`）但 `items` 只有一条 platform
 * 摘要、`next_cursor` 恒为 null。这里按「取第一条」处理，并对空 items 显式给空态，
 * 而不是把空数组当成 0 个告警（那是「没数据」冒充「一切正常」）。
 * ## 为什么有「暂停申请」而没有「暂停」按钮
 *
 * 暂停新动作（`safety.pause_new_actions`）同样是 **MG-09 受审操作**：
 * 提交只是申请，要另一人审批后才会生效。这一条特别容易写错——
 * 后端要求「至少真的暂停点东西」（`31:708`），一份什么都不暂停的申请
 * 走完双人审批只会留下一条「平台上被保护了」的假审计。所以表单层先拦。
 */
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import type {
  ConfigurationView,
  OperationView,
  Page,
  RuntimeSummary,
} from '@/shared/api/types'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import type { ApplyTarget, FieldSpec } from '@/features/apply-operation/types'
import { CONSOLE_ACTIONS } from '@/shared/contracts/console-catalog'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const session = useAdminSessionStore()

const summaryQuery = useQuery({
  queryKey: computed(() => adminQueryKey(session.state.operatorId, 'runtime-summary')),
  queryFn: () => api.get<Page<RuntimeSummary>>(ENDPOINTS.runtimeSummary),
  enabled: computed(() => session.isAuthenticated),
})

const summary = computed<RuntimeSummary | null>(
  () => summaryQuery.data.value?.items?.[0] ?? null,
)

const error = computed(() => {
  const value = summaryQuery.error.value
  return value instanceof ApiError ? value : null
})

/** 告警按严重度展开成稳定顺序的行（未知级别不丢，排在后面）。 */
const SEVERITY_ORDER = ['critical', 'error', 'high', 'warning', 'info', 'low']
const alertRows = computed(() => {
  const rows = Object.entries(summary.value?.alerts_by_severity ?? {}).map(([key, count]) => ({
    key,
    count,
  }))
  const rank = (key: string) => {
    const index = SEVERITY_ORDER.indexOf(key.toLowerCase())
    return index === -1 ? SEVERITY_ORDER.length : index
  }
  return rows.sort((a, b) => rank(a.key) - rank(b.key) || a.key.localeCompare(b.key))
})

/** 后端里「不等于完成」的四个状态优先展示，避免运维只看 executed 就放心。 */
const NON_TERMINAL = ['unknown', 'pending_approval', 'approved', 'executing']
const operationRows = computed(() => {
  const counts = summary.value?.operations_by_status ?? {}
  const keys = Object.keys(counts)
  const order = [...NON_TERMINAL.filter((k) => keys.includes(k)), ...keys.filter((k) => !NON_TERMINAL.includes(k)).sort()]
  return order.map((key) => ({ key, count: counts[key] ?? 0 }))
})

const unknownCount = computed(() => summary.value?.operations_by_status?.unknown ?? 0)

const guardPaused = computed(() => {
  const guard = summary.value?.runtime_guard
  if (!guard) {
    return false
  }
  return Boolean(guard.pause_new_work) || Boolean(guard.pause_new_external_effects)
})

const guardEntries = computed(() =>
  Object.entries(summary.value?.runtime_guard ?? {}).map(([key, value]) => ({ key, value })),
)

const observedAt = computed(() => {
  const value = summary.value?.observed_at
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
})

const refreshing = ref(false)

async function refresh() {
  refreshing.value = true
  try {
    await summaryQuery.refetch()
  } finally {
    refreshing.value = false
  }
}

// ---------------------------------------------------------------------------
// 暂停新动作申请（safety.pause_new_actions）
// ---------------------------------------------------------------------------

const pauseOpen = ref(false)

/**
 * `expected_revision` 的唯一可信来源是 MG-15 的当前生效版本。
 * MG-13 只有 guard 投影（version_no/flag/count），**没有 revision**；
 * 若拿 version_no 或让用户手填，就是在编一个 CAS 版本号。
 */
const guardConfigQuery = useQuery({
  queryKey: computed(() =>
    adminQueryKey(
      session.state.operatorId,
      'configuration-view',
      'account.runtime_guard',
      'platform',
    ),
  ),
  queryFn: () =>
    api.get<ConfigurationView>(ENDPOINTS.configuration('account.runtime_guard'), {
      query: { scope: 'platform' },
    }),
  enabled: computed(() => session.isAuthenticated),
})

const guardConfig = computed<ConfigurationView | null>(() => guardConfigQuery.data.value ?? null)

const guardConfigError = computed(() => {
  const value = guardConfigQuery.error.value
  return value instanceof ApiError ? value : null
})

/** 当前生效版本（version_id 与 active_version_id 相同的那一版）。 */
const activeGuardVersion = computed(() => {
  const view = guardConfig.value
  if (!view?.active_version_id) {
    return null
  }
  return view.versions.find((version) => version.version_id === view.active_version_id) ?? null
})

const expectedRevision = computed(() => activeGuardVersion.value?.revision ?? '')

/** 只读预填：期望修订号由 MG-15 当前生效版本给出（用户可能先开对话框后到数据）。 */
const pauseInitial = computed<Record<string, string>>(() => ({
  expected_revision: expectedRevision.value,
}))

const pauseBlockedReason = computed<string | undefined>(() => {
  if (guardConfigQuery.isPending.value) {
    return '正在读取运行阻断配置（account.runtime_guard）的当前版本…'
  }
  if (guardConfigError.value) {
    return `取不到 account.runtime_guard 当前版本（${describeAdminError(
      guardConfigError.value,
    )}），无法预填 expected_revision；不能手填版本号，请稍后重试。`
  }
  if (!guardConfig.value?.active_version_id) {
    return 'account.runtime_guard 还没有生效版本，取不到 expected_revision，暂停申请无法发起（不允许手填版本号）。'
  }
  if (!activeGuardVersion.value) {
    return 'MG-15 的版本列表未包含当前生效版本，取不到 expected_revision，暂停申请暂不可发起。'
  }
  return undefined
})

/**
 * 暂停申请的 target：**被改的那个配置版本**，不是「被停的业务对象」。
 *
 * 依据（逐条可核对）：
 * - `admin_catalog.py:354-367`：`safety.pause_new_actions` 的 `resource_type`
 *   是 `configuration`、`creates_resource=False` → 目标必须是已存在的配置对象；
 * - `31:708`：「configuration，key 固定 account.runtime_guard；scope 仅 platform/tenant」
 *   ——暂停不是去改 tenant/account 行，而是往 guard 配置里**加阻断**；
 * - `admin_operations.py:610-614`：非新建动作**必须带** `resource_id`，所以这里
 *   必须给一个真实配置 id，不能留空；
 * - `admin_configurations.py:626-631`：configuration 目标的 `resource_id` 就是
 *   配置**版本 id**、`scope` 是 scope_key（front 传 `version_id`，见
 *   `ConfigurationKeyCard.vue` 的 publish target）——与 MG-15 的
 *   `active_version_id` 同一实体。
 *
 * 因此 `resource_id` 取 `account.runtime_guard` 的**当前生效版本 id**，
 * `expected_revision` 取该版本的 revision：两者指向同一个被乐观锁保护的版本行。
 * `scope: 'platform'` 也是必需的——`admin_operations.py:646-648` 只对
 * `configuration && scope=="platform"` 豁免 `tenant_id`，不传 scope 会被要求
 * 带租户 id（必 422）。
 */
const pauseTarget = computed<ApplyTarget>(() => ({
  resource_type: 'configuration',
  resource_id: guardConfig.value?.active_version_id ?? null,
  config_key: 'account.runtime_guard',
  scope: 'platform',
}))

const pauseFields: readonly FieldSpec[] = [
  {
    name: 'expected_revision',
    label: '期望修订号（MG-15 当前生效版本）',
    required: true,
    readonly: true,
    hint: '取自 account.runtime_guard 当前生效版本的 revision；只读，避免手改出一个不存在的版本。',
  },
  {
    name: 'pause_new_work',
    label: '暂停新的工作流动作（pause_new_work）',
    required: false,
    kind: 'checkbox',
    optionNotes: {
      true: '勾选后提交 pause_new_work=true；不勾则这个字段根本不会出现在请求里（不会发 false）。',
    },
  },
  {
    name: 'pause_new_external_effects',
    label: '暂停新的外部副作用（pause_new_external_effects）',
    required: false,
    kind: 'checkbox',
    optionNotes: {
      true: '同上：不勾就不发这个字段。两个都勾则两项都真的暂停。',
    },
  },
  {
    name: 'blocked_actions',
    label: '新增阻断的动作键（blocked_actions，可选）',
    required: false,
    kind: 'multiselect',
    options: CONSOLE_ACTIONS,
    hint: '只列出管理端已注册的 21 个动作键。客户侧动作不在清单里（已知缺口 UE-perm-02），所以这一项拦不到客户侧行为——请如实评估影响面。',
  },
  {
    name: 'reason_code',
    label: '原因码（注册安全码）',
    required: true,
    ascii: true,
    maxLength: 64,
    hint: '仅可打印 ASCII，≤64 字符，如 SAFETY_PAUSE。',
  },
]

/**
 * 前端先拦「空暂停」：三项（两个 pause_* + blocked_actions）至少用一项。
 * 后端 `_validate_blocked_actions` 仍会 422 再拦一次，这里只是让人
 * 在填表时就看见，而不是走完审批才发现自己什么都没停。
 */
function pauseGuard(parameters: Record<string, unknown>): string | null {
  const anyFlag =
    parameters.pause_new_work === true || parameters.pause_new_external_effects === true
  const blocked = parameters.blocked_actions
  const anyBlocked = Array.isArray(blocked) && blocked.length > 0
  if (anyFlag || anyBlocked) {
    return null
  }
  return '这是一份暂停申请，至少要用上其中一项：勾选一个 pause_*，或至少选一个要阻断的动作。三项都不选的「暂停」不会暂停任何东西，后端也会拒绝。'
}

function openPause() {
  pauseOpen.value = true
}

function onPauseApplied(_operation: OperationView) {
  void summaryQuery.refetch()
}

function onPauseConflict() {
  void guardConfigQuery.refetch()
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>运行摘要</h1>
      <p class="sr-muted">
        MG-13 只读安全摘要：只有计数与 CFG-031 当前生效版本的安全投影，
        不含任意 SQL、内部地址、原文或密钥。本页不直接改 guard；
        需要暂停时只能**申请**（MG-09 受审操作，第二人审批）。
      </p>
    </header>

    <div class="sr-toolbar">
      <Button :loading="refreshing || summaryQuery.isFetching.value" @click="refresh">
        刷新
      </Button>
      <span v-if="summary" class="sr-muted">观测时间：{{ observedAt }}</span>
    </div>

    <States v-if="summaryQuery.isPending.value" kind="loading" title="正在加载运行摘要…" />

    <States
      v-else-if="error"
      kind="error"
      :title="describeAdminError(error)"
      :description="`error=${error.code}${error.reason ? ` / reason=${error.reason}` : ''}`"
      :trace-id="error.traceId"
      retryable
      @retry="refresh"
    />

    <!-- 空 items 不等于「没有告警」：说清楚是没拿到摘要 -->
    <States
      v-else-if="!summary"
      kind="empty"
      title="暂无可用的运行摘要"
      description="后端没有返回 platform 摘要（不是「零告警」）。请稍后刷新确认。"
    />

    <template v-else>
      <p v-if="unknownCount > 0" class="sr-banner sr-banner--warning" role="alert">
        有 <strong>{{ unknownCount }}</strong> 个操作处于 unknown（结果未知）：
        需要人工核对真实结果，<strong>不要重新发起</strong>。
      </p>

      <section class="sr-card" aria-labelledby="rt-counters">
        <h2 id="rt-counters" class="sr-card__title">关键计数</h2>
        <dl class="sr-dl">
          <dt>待处理死信</dt>
          <dd>{{ summary.dead_letters_pending }}</dd>
          <dt>过期未核对的操作</dt>
          <dd>{{ summary.operations_expired_unreconciled }}</dd>
          <dt>运行阻断（CFG-031）</dt>
          <dd>
            <span v-if="summary.runtime_guard === null" class="sr-tag">未配置</span>
            <span v-else-if="guardPaused" class="sr-tag sr-tag--status-failed">已加阻断</span>
            <span v-else class="sr-tag sr-tag--status-executed">未加阻断</span>
          </dd>
          <dt>统计范围</dt>
          <dd>{{ summary.scope }}</dd>
        </dl>
      </section>

      <section class="sr-card" aria-labelledby="rt-alerts">
        <h2 id="rt-alerts" class="sr-card__title">告警（按严重度）</h2>
        <p v-if="alertRows.length === 0" class="sr-muted">当前没有告警计数返回。</p>
        <ul v-else class="sr-tags">
          <li v-for="row in alertRows" :key="row.key">
            <span class="sr-tag">{{ row.key }}：{{ row.count }}</span>
          </li>
        </ul>
      </section>

      <section class="sr-card" aria-labelledby="rt-ops">
        <h2 id="rt-ops" class="sr-card__title">操作状态分布</h2>
        <p v-if="operationRows.length === 0" class="sr-muted">当前没有操作。</p>
        <ul v-else class="sr-tags">
          <li v-for="row in operationRows" :key="row.key">
            <span class="sr-tag" :class="`sr-tag--status-${row.key}`">
              {{ row.key }}：{{ row.count }}
            </span>
          </li>
        </ul>
        <p class="sr-field__hint">
          「已批准」与「执行中」都不等于完成；unknown 需按 command 核对。
        </p>
      </section>

      <section v-if="summary.runtime_guard" class="sr-card" aria-labelledby="rt-guard">
        <h2 id="rt-guard" class="sr-card__title">运行阻断版本（只读投影）</h2>
        <dl class="sr-dl">
          <template v-for="entry in guardEntries" :key="entry.key">
            <dt>{{ entry.key }}</dt>
            <dd class="sr-mono">{{ String(entry.value) }}</dd>
          </template>
        </dl>
      </section>
    </template>

    <section class="sr-card" aria-labelledby="rt-pause">
      <h2 id="rt-pause" class="sr-card__title">暂停新动作（申请）</h2>
      <p class="sr-muted">
        <code>safety.pause_new_actions</code> 是一份<strong>暂停申请</strong>：
        提交后进入审批，不会立刻生效，也<strong>至少要用上其中一项</strong>
        （暂停新的工作流动作 / 暂停新的外部副作用 / 新增阻断的动作键）。
        三项都不选的「暂停」什么都不会停，后端会直接拒绝。
      </p>
      <p v-if="expectedRevision" class="sr-muted">
        CFG-031 当前生效版本 revision：<code class="sr-mono">{{ expectedRevision }}</code>
        （暂停申请会以它为 expected_revision，只读）
      </p>
      <p v-if="pauseBlockedReason" class="sr-banner sr-banner--warning" role="status">
        {{ pauseBlockedReason }}
      </p>
      <div class="sr-row">
        <Button variant="primary" @click="openPause">申请暂停新动作</Button>
      </div>
    </section>

    <ApplyOperationDialog
      :open="pauseOpen"
      title="申请暂停新动作"
      action-key="safety.pause_new_actions"
      :target="pauseTarget"
      :fields="pauseFields"
      :initial="pauseInitial"
      :blocked-reason="pauseBlockedReason"
      intro="这是暂停申请，不是即时开关：需另一位有资格人员审批后才生效。"
      :guard="pauseGuard"
      @update:open="(open) => (pauseOpen = open)"
      @applied="onPauseApplied"
      @conflict="onPauseConflict"
    />
  </div>
</template>
