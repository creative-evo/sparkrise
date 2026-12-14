<script setup lang="ts">
/**
 * AD-003 权益 / 价格 / 模型状态（MG-06 + MG-09/11）。
 *
 * ## 版本对照能显示到哪一步
 *
 * `PolicyAdminSummary`（MG-06）**不返回策略体**：字段只有
 * policy_id / policy_key / scope_key / catalog_scope / version_no /
 * schema_version / status / activated_at / created_at / revision。
 * 所以两版对照只能比**元数据**（版本号、状态、schema、作用域、时间、修订号），
 * 正文差异本页显示不了——页面明确写出这一点，并用 MG-15 单独展示
 * 「当前生效版本」的策略体（`document`），不把「看得到生效版」说成「看得到历史版」。
 *
 * ## 申请而不是直接改
 *
 * `23` §12 AD-003：「草稿与激活**申请**」。草稿走 `policy.create_draft`，
 * 激活走 `policy.activate`（第二人审批），都通过 MG-09 发起。
 * 激活参数里的 `preview_token` 来自 MG-17 十分钟预览——本页尚未接线预览步骤
 * （第 3 批配置族统一做），因此这里要求粘贴已有 token 并**如实说明缺口**，
 * 不伪造一个 token。
 */
import { computed, ref } from 'vue'
import { useInfiniteQuery, useQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import type {
  ConfigurationView,
  OperationView,
  Page,
  PolicyAdminSummary,
} from '@/shared/api/types'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import type { ApplyTarget, FieldSpec } from '@/features/apply-operation/types'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const PAGE_SIZE = 20

/** 策略键 → MG-15 的配置键（CFG-001/002/003）。 */
const CONFIG_KEY: Record<string, string> = {
  feature_access: 'account.feature_access',
  pricing: 'account.pricing',
  model_budget: 'account.model_budget_limits',
}

const POLICY_KEY_OPTIONS = [
  { value: '', label: '全部策略' },
  { value: 'feature_access', label: 'feature_access（权益）' },
  { value: 'pricing', label: 'pricing（价格）' },
  { value: 'model_budget', label: 'model_budget（模型预算）' },
] as const

const session = useAdminSessionStore()

const policyKey = ref('')
const scopeKey = ref('')

const policiesQuery = useInfiniteQuery({
  queryKey: computed(() =>
    adminQueryKey(session.state.operatorId, 'policy-versions', policyKey.value, scopeKey.value),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<PolicyAdminSummary>>(ENDPOINTS.policyVersions, {
      query: {
        policy_key: policyKey.value,
        scope_key: scopeKey.value,
        limit: PAGE_SIZE,
        cursor: pageParam,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated),
})

const policies = computed(() =>
  (policiesQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)

const listError = computed(() => {
  const value = policiesQuery.error.value
  return value instanceof ApiError ? value : null
})

function reload() {
  void policiesQuery.refetch()
}

// ---------------------------------------------------------------------------
// 版本对照（元数据 + 当前生效正文）
// ---------------------------------------------------------------------------

const compareAId = ref<string | null>(null)
const compareBId = ref<string | null>(null)

const compareA = computed(() => policies.value.find((p) => p.policy_id === compareAId.value) ?? null)
const compareB = computed(() => policies.value.find((p) => p.policy_id === compareBId.value) ?? null)

/** scope_key（`platform` / `tenant:<id>`）→ MG-15 需要的 scope 参数。 */
function scopeParamsOf(policy: PolicyAdminSummary): { scope: string; tenant_id?: string } | null {
  if (policy.scope_key.startsWith('tenant:')) {
    return { scope: 'tenant', tenant_id: policy.scope_key.slice('tenant:'.length) }
  }
  if (policy.scope_key === 'platform') {
    return { scope: 'platform' }
  }
  // business_policy 只支持 platform/tenant；其他前缀不猜，交给用户看提示
  return null
}

const compareRows = computed(() => {
  const a = compareA.value
  const b = compareB.value
  if (!a || !b) {
    return []
  }
  const rows: Array<{ label: string; a: string; b: string; differ: boolean }> = [
    { label: '版本号', a: String(a.version_no), b: String(b.version_no) },
    { label: '状态', a: a.status, b: b.status },
    { label: 'schema', a: a.schema_version, b: b.schema_version },
    { label: '策略键', a: a.policy_key, b: b.policy_key },
    { label: '作用域', a: a.scope_key, b: b.scope_key },
    { label: '目录作用域', a: a.catalog_scope, b: b.catalog_scope },
    { label: '激活时间', a: formatTime(a.activated_at), b: formatTime(b.activated_at) },
    { label: '创建时间', a: formatTime(a.created_at), b: formatTime(b.created_at) },
    { label: '修订号', a: a.revision, b: b.revision },
  ].map((row) => ({ ...row, differ: row.a !== row.b }))
  return rows
})

/** 选中项里若有「当前策略键/作用域」的生效版本，就取 MG-15 的 document。 */
const activeLookup = computed(() => {
  const candidate = [compareA.value, compareB.value].find(
    (p): p is PolicyAdminSummary => p !== null && p.status === 'active',
  )
  if (!candidate) {
    return null
  }
  const configKey = CONFIG_KEY[candidate.policy_key]
  const scope = scopeParamsOf(candidate)
  if (!configKey || !scope) {
    return null
  }
  return { configKey, ...scope }
})

const bodyQuery = useQuery({
  queryKey: computed(() => [
    ...adminQueryKey(
      session.state.operatorId,
      'configuration-view',
      activeLookup.value?.configKey ?? '-',
      activeLookup.value?.scope ?? '-',
      activeLookup.value?.tenant_id ?? '-',
    ),
  ]),
  queryFn: () =>
    api.get<ConfigurationView>(ENDPOINTS.configuration(activeLookup.value?.configKey ?? ''), {
      query: {
        scope: activeLookup.value?.scope,
        tenant_id: activeLookup.value?.tenant_id,
      },
    }),
  enabled: computed(() => session.isAuthenticated && activeLookup.value !== null),
})

const activeBody = computed(() => bodyQuery.data.value ?? null)
const bodyError = computed(() => {
  const value = bodyQuery.error.value
  return value instanceof ApiError ? value : null
})

function setCompare(slot: 'a' | 'b', policyId: string) {
  if (slot === 'a') {
    compareAId.value = policyId
  } else {
    compareBId.value = policyId
  }
}

function clearCompare() {
  compareAId.value = null
  compareBId.value = null
}

// ---------------------------------------------------------------------------
// 申请（草稿 / 激活）
// ---------------------------------------------------------------------------

type ApplyMode = 'create_draft' | 'activate'

const applyMode = ref<ApplyMode | null>(null)
const applyRow = ref<PolicyAdminSummary | null>(null)

const DRAFT_FIELDS: readonly FieldSpec[] = [
  {
    name: 'document',
    label: '策略体（JSON 对象）',
    required: true,
    kind: 'json',
    hint: '按该策略键已注册的 schema 填写；未注册字段会被 422 拒绝。',
  },
  {
    name: 'reason_code',
    label: '原因码（注册安全码）',
    required: true,
    ascii: true,
    maxLength: 64,
    hint: '仅可打印 ASCII，≤64 字符，如 CFG_CHANGE。',
  },
  {
    name: 'based_on_policy_id',
    label: '基于的策略版本 ID（可选）',
    required: false,
    hint: '从列表里复制 policy_id；用于「在已有版本上改」。',
  },
]

const activateFields = computed<readonly FieldSpec[]>(() => [
  {
    name: 'expected_revision',
    label: '期望修订号（服务端返回）',
    required: true,
    readonly: true,
    hint: '取自该行 revision，用于乐观锁；不可手改。',
  },
  {
    name: 'preview_token',
    label: '预览凭证 preview_token',
    required: true,
    hint: '来自 MG-17 十分钟预览（本页尚未接线，需粘贴已取得的 token）。',
  },
  {
    name: 'reason_code',
    label: '原因码（注册安全码）',
    required: true,
    ascii: true,
    maxLength: 64,
    hint: '仅可打印 ASCII，≤64 字符，如 POLICY_ACTIVATE。',
  },
])

const applyTitle = computed(() =>
  applyMode.value === 'activate' ? '申请激活策略版本' : '申请新建策略草稿',
)

const applyTarget = computed<ApplyTarget>(() => {
  if (applyMode.value === 'activate' && applyRow.value) {
    // 已存在对象：必须是 business_policy + resource_id（平台级对象，不需要 tenant_id）
    return { resource_type: 'business_policy', resource_id: applyRow.value.policy_id }
  }
  return { resource_type: 'business_policy' }
})

const applyActionKey = computed(() =>
  applyMode.value === 'activate' ? 'policy.activate' : 'policy.create_draft',
)

const applyInitial = computed<Record<string, string>>(() => {
  if (applyMode.value === 'activate' && applyRow.value) {
    const initial: Record<string, string> = {
      expected_revision: applyRow.value.revision,
      preview_token: '',
      reason_code: '',
    }
    return initial
  }
  return { document: '', reason_code: '', based_on_policy_id: '' }
})

function openDraft() {
  applyMode.value = 'create_draft'
  applyRow.value = null
}

function openActivate(policy: PolicyAdminSummary) {
  applyMode.value = 'activate'
  applyRow.value = policy
}

function onApplied(_operation: OperationView) {
  void policiesQuery.refetch()
}

function onConflict() {
  void policiesQuery.refetch()
}

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

function statusClass(status: string): string {
  if (status === 'active') {
    return 'sr-tag--status-executed'
  }
  if (status === 'retired') {
    return 'sr-tag--status-expired'
  }
  return 'sr-tag--status-pending_approval'
}

function isSelected(id: string): boolean {
  return id === compareAId.value || id === compareBId.value
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>权益与价格</h1>
      <p class="sr-muted">
        MG-06 策略版本只读；草稿与激活是<strong>申请</strong>（MG-09），需第二人审批。
        策略体只对「当前生效版本」可见，历史版本正文不返回。
      </p>
    </header>

    <div class="sr-toolbar">
      <div class="sr-field">
        <label class="sr-field__label" for="policy-key">策略键</label>
        <select id="policy-key" v-model="policyKey" class="sr-select">
          <option v-for="option in POLICY_KEY_OPTIONS" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
      </div>
      <div class="sr-field">
        <label class="sr-field__label" for="policy-scope">作用域 scope_key（可选）</label>
        <input
          id="policy-scope"
          v-model="scopeKey"
          class="sr-input"
          placeholder="platform 或 tenant:&lt;id&gt;"
        />
      </div>
      <Button :loading="policiesQuery.isFetching.value" @click="reload">刷新</Button>
      <Button variant="primary" @click="openDraft">申请新建草稿</Button>
    </div>

    <States v-if="policiesQuery.isPending.value" kind="loading" title="正在加载策略版本…" />

    <States
      v-else-if="listError"
      kind="error"
      :title="describeAdminError(listError)"
      :description="`error=${listError.code}${listError.reason ? ` / reason=${listError.reason}` : ''}`"
      :trace-id="listError.traceId"
      retryable
      @retry="reload"
    />

    <States
      v-else-if="policies.length === 0"
      kind="empty"
      title="没有匹配的策略版本"
      description="换一个策略键或作用域；也可以先申请新建草稿。"
    />

    <div v-else class="sr-stack">
      <div class="sr-table-wrap">
        <table class="sr-table">
          <caption class="sr-visually-hidden">策略版本列表</caption>
          <thead>
            <tr>
              <th scope="col">版本</th>
              <th scope="col">策略 / 作用域</th>
              <th scope="col">状态</th>
              <th scope="col">schema</th>
              <th scope="col">激活时间</th>
              <th scope="col">修订号</th>
              <th scope="col">对照 / 申请</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="policy in policies"
              :key="policy.policy_id"
              :class="{ 'is-compared': isSelected(policy.policy_id) }"
            >
              <td class="sr-mono">
                v{{ policy.version_no }}
                <div class="sr-muted">{{ policy.policy_id }}</div>
              </td>
              <td>
                <div class="sr-mono">{{ policy.policy_key }}</div>
                <div class="sr-muted">{{ policy.scope_key }}</div>
              </td>
              <td>
                <span class="sr-tag" :class="statusClass(policy.status)">{{ policy.status }}</span>
              </td>
              <td class="sr-mono">{{ policy.schema_version }}</td>
              <td>{{ formatTime(policy.activated_at) }}</td>
              <td class="sr-mono">{{ policy.revision }}</td>
              <td>
                <div class="sr-table__actions">
                  <Button @click="setCompare('a', policy.policy_id)">设为 A</Button>
                  <Button @click="setCompare('b', policy.policy_id)">设为 B</Button>
                  <Button
                    :disabled="policy.status === 'active'"
                    :disabled-reason="policy.status === 'active' ? '该版本已经是生效版本' : undefined"
                    @click="openActivate(policy)"
                  >
                    申请激活
                  </Button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="policiesQuery.hasNextPage.value" class="sr-row">
        <Button
          :loading="policiesQuery.isFetchingNextPage.value"
          @click="policiesQuery.fetchNextPage()"
        >
          加载更多
        </Button>
      </div>
      <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
    </div>

    <!-- 版本对照 -->
    <section class="sr-card" aria-labelledby="compare-title">
      <div class="sr-row" style="justify-content: space-between">
        <h2 id="compare-title" class="sr-card__title" style="margin: 0">版本对照</h2>
        <Button v-if="compareA || compareB" @click="clearCompare">清空对照</Button>
      </div>

      <p v-if="!compareA || !compareB" class="sr-muted">
        在列表里把两行分别设为 A / B 即可对照。
      </p>

      <template v-else>
        <table class="sr-table">
          <caption class="sr-visually-hidden">策略版本元数据对照</caption>
          <thead>
            <tr>
              <th scope="col">字段</th>
              <th scope="col">A · v{{ compareA.version_no }}</th>
              <th scope="col">B · v{{ compareB.version_no }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in compareRows" :key="row.label" :class="{ 'is-diff': row.differ }">
              <th scope="row">{{ row.label }}</th>
              <td class="sr-mono">{{ row.a }}</td>
              <td class="sr-mono">{{ row.b }}</td>
            </tr>
          </tbody>
        </table>

        <p class="sr-banner sr-banner--warning" role="status">
          MG-06 不返回策略体，所以这里只能对照<strong>元数据</strong>（版本号/状态/schema/
          作用域/时间/修订号）。**正文差异需后端提供策略体**；当前仅能查看「当前生效版本」的正文。
        </p>

        <div v-if="activeLookup" class="sr-stack">
          <h3 class="sr-card__title">当前生效策略体（MG-15，只读）</h3>
          <States v-if="bodyQuery.isPending.value" kind="loading" title="正在读取生效版本…" />
          <p v-else-if="bodyError" class="sr-banner sr-banner--danger" role="alert">
            {{ describeAdminError(bodyError) }}
          </p>
          <p v-else-if="activeBody?.document_redacted" class="sr-banner sr-banner--warning" role="status">
            当前岗位不能查看该策略体原文（含财务字段，仅 F/A 可读）；只返回
            <code>document_redacted=true</code>。
          </p>
          <pre v-else-if="activeBody?.document" class="sr-json">{{
            JSON.stringify(activeBody.document, null, 2)
          }}</pre>
          <p v-else class="sr-muted">该作用域当前没有生效版本。</p>
        </div>
        <p v-else class="sr-muted">
          A/B 里没有生效版本，或作用域不是 platform / tenant:&lt;id&gt;，无法定位策略体。
        </p>
      </template>
    </section>

    <ApplyOperationDialog
      :open="applyMode !== null"
      :title="applyTitle"
      :action-key="applyActionKey"
      :target="applyTarget"
      :fields="applyMode === 'activate' ? activateFields : DRAFT_FIELDS"
      :initial="applyInitial"
      :intro="
        applyMode === 'activate'
          ? '激活会改变平台权益/价格的实际生效值，需第二人审批。'
          : '草稿创建后并不生效；生效要再走一次激活审批。'
      "
      @update:open="(open) => { if (!open) applyMode = null }"
      @applied="onApplied"
      @conflict="onConflict"
    />
  </div>
</template>

<style scoped>
.is-compared {
  background: var(--sr-color-primary-weak);
}

.is-diff td,
.is-diff th {
  background: var(--sr-color-warning-weak);
}

.sr-json {
  margin: 0;
  padding: var(--sr-space-3);
  background: var(--sr-color-surface-muted);
  border: 1px solid var(--sr-color-border);
  border-radius: var(--sr-radius-sm);
  font-family: var(--sr-font-mono);
  font-size: 12px;
  overflow: auto;
  max-height: 360px;
}
</style>
