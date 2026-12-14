<script setup lang="ts">
/**
 * AD-005 运维操作页（MG-09~12）。
 *
 * ## 为什么「能不能审批」不在这里算
 *
 * `23` §12 原文：同一 UI mine/approvable/visible，具体 approve/execute
 * 「由当前 operation actions 提示并**服务器再验**」。
 * 于是本页只渲染后端每条 operation 的 `actions`：岗位、MFA 新鲜度、
 * 是否本人、是否过期四种条件全在服务端算（`operation_actions`）。
 * 前端复制一份判断，MFA 一过窗就会显示「可以点」然后 403。
 *
 * ## approved ≠ executed
 *
 * 状态原样透出（`MG-10`）：`approved` 显示「已批准待执行」，绝不写成「已完成」；
 * `unknown` 显示「结果未知，需核对」，且**不提供重新发起**——重新发起会产生
 * 第二条命令，而第一条可能已经生效。
 *
 * ## 审批必须带参数 hash
 *
 * 审批前先取 MG-10 详情看 `request_preview`，再把**详情返回的** `request_hash`
 * 提交回去（`MG-11` 绑定原意图）。用列表里的 hash 也行，但详情能让人
 * 真看到参数，而不是只看一个 hash 就盲批。
 */
import { computed, ref } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import { REASON } from '@/shared/api/types'
import type { OperationScope, OperationView, Page } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const PAGE_SIZE = 20

const session = useAdminSessionStore()

const scope = ref<OperationScope>('mine')
const statusFilter = ref('')

const SCOPES: ReadonlyArray<{ value: OperationScope; label: string; hint: string }> = [
  { value: 'mine', label: '我发起的', hint: '本人申请的操作' },
  { value: 'approvable', label: '待我审批', hint: '服务端按岗位筛选：待审批 + 非本人 + 未过期' },
  { value: 'visible', label: '全部可见', hint: '本人相关或 A/R 审计范围' },
]

const operationsQuery = useInfiniteQuery({
  queryKey: computed(() =>
    adminQueryKey(session.state.operatorId, 'operations', scope.value, statusFilter.value),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<OperationView>>(ENDPOINTS.operations, {
      query: {
        view: scope.value,
        status: statusFilter.value,
        limit: PAGE_SIZE,
        cursor: pageParam,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated),
})

const operations = computed(() =>
  (operationsQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)
const listError = computed(() => {
  const value = operationsQuery.error.value
  return value instanceof ApiError ? value : null
})

function reload() {
  void operationsQuery.refetch()
}

/** 状态文案：把「不等于完成」的状态写清楚，避免误读为已生效。 */
const STATUS_LABEL: Record<string, string> = {
  pending_approval: '待审批',
  approved: '已批准·待执行',
  rejected: '已拒绝',
  expired: '已过期',
  executing: '执行中',
  executed: '已执行',
  failed: '执行失败',
  unknown: '结果未知·需核对',
}

function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status
}

/** safe_reasons（后端最多 8 个注册码）→ 人话，解释按钮为什么是灰的。 */
const REASON_HINT: Record<string, string> = {
  AWAITING_APPROVAL: '等待他人审批',
  AWAITING_EXECUTION: '已批准，等待执行',
  EXECUTION_UNKNOWN: '上次执行结果未知，先核对',
  OPERATION_EXPIRED: '已过期，需重新申请',
  MFA_REQUIRED: '本次 MFA 超出 5 分钟，需重新验证',
  APPLY_ROLE_REQUIRED: '当前岗位无该动作的申请资格',
}

function reasonHint(code: string): string {
  return REASON_HINT[code] ?? code
}

function shortHash(hash: string): string {
  return hash.length > 12 ? `${hash.slice(0, 12)}…` : hash
}

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

// ---------------------------------------------------------------------------
// 详情 + 审批
// ---------------------------------------------------------------------------

const detail = ref<OperationView | null>(null)
const detailLoading = ref(false)
const detailError = ref<string | null>(null)
const dialogOpen = ref(false)

const rejecting = ref(false)
const rejectReason = ref('')
const acting = ref(false)
const actionError = ref<string | null>(null)
const actionTrace = ref<string | null>(null)
const actionNotice = ref<string | null>(null)

const rejectReasonOptions = [
  REASON.operationChanged,
  'POLICY_NOT_APPROVED',
  'INSUFFICIENT_EVIDENCE',
  'SCOPE_MISMATCH',
]

async function openDetail(operationId: string) {
  dialogOpen.value = true
  detailLoading.value = true
  detail.value = null
  detailError.value = null
  actionError.value = null
  actionTrace.value = null
  actionNotice.value = null
  rejecting.value = false
  rejectReason.value = ''
  try {
    detail.value = await api.get<OperationView>(ENDPOINTS.operation(operationId))
  } catch (error) {
    detailError.value = error instanceof ApiError ? describeAdminError(error) : '详情加载失败'
  } finally {
    detailLoading.value = false
  }
}

function closeDetail() {
  if (acting.value) {
    return
  }
  dialogOpen.value = false
}

const previewFields = computed(() => detail.value?.request_preview?.fields ?? [])

async function decide(decision: 'approve' | 'reject') {
  const current = detail.value
  if (!current) {
    return
  }
  if (decision === 'reject' && !rejectReason.value.trim()) {
    actionError.value = '拒绝必须给出原因码（写入审计）'
    return
  }
  acting.value = true
  actionError.value = null
  actionTrace.value = null
  actionNotice.value = null
  try {
    const updated = await api.post<OperationView>(ENDPOINTS.operationApprovals(current.operation_id), {
      // 审批绑定观看时的参数 hash：参数在审批前后被改过会被 409 OPERATION_CHANGED 拦下
      request_hash: current.request_preview?.request_hash ?? current.request_hash,
      decision,
      ...(decision === 'reject' ? { reason: rejectReason.value.trim() } : {}),
      expected_revision: current.revision,
    })
    detail.value = updated
    actionNotice.value =
      decision === 'approve'
        ? '已批准。注意：批准不等于执行完成，执行需由原申请人发起（MG-12）。'
        : '已拒绝。'
    void operationsQuery.refetch()
  } catch (error) {
    if (error instanceof ApiError) {
      actionError.value = describeAdminError(error)
      actionTrace.value = error.traceId || null
    } else {
      actionError.value = '审批未完成，请稍后重试'
    }
  } finally {
    acting.value = false
  }
}

/**
 * 执行请求。后端当前**没有注册任何 owner 执行适配器**，所以必定返回
 * 503 NOT_IMPLEMENTED 并保持 approved——页面如实转述，不把「已请求」
 * 说成「已执行」。
 */
async function requestExecution(operationId: string) {
  actionError.value = null
  actionTrace.value = null
  actionNotice.value = null
  acting.value = true
  try {
    const updated = await api.post<OperationView>(ENDPOINTS.operationExecution(operationId))
    detail.value = updated
    actionNotice.value = '执行请求已受理。'
    void operationsQuery.refetch()
  } catch (error) {
    if (error instanceof ApiError) {
      // NOT_IMPLEMENTED 不是页面缺陷，而是后端按契约拒绝；原样说明
      actionError.value = error.isNotImplemented
        ? error.message
        : describeAdminError(error)
      actionTrace.value = error.traceId || null
    } else {
      actionError.value = '执行请求未完成，请稍后重试'
    }
  } finally {
    acting.value = false
  }
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>运维操作</h1>
      <p class="sr-muted">
        MG-09~12：参数 hash + 第二人审批 + 执行 + unknown 核对。
        「已批准」不等于「已执行」；状态一律原样显示。
      </p>
    </header>

    <div class="sr-toolbar" role="group" aria-label="可见范围">
      <Button
        v-for="item in SCOPES"
        :key="item.value"
        :variant="scope === item.value ? 'primary' : 'default'"
        :title="item.hint"
        @click="scope = item.value"
      >
        {{ item.label }}
      </Button>

      <div class="sr-field">
        <label class="sr-field__label" for="op-status">状态筛选</label>
        <select id="op-status" v-model="statusFilter" class="sr-select">
          <option value="">全部</option>
          <option value="pending_approval">pending_approval</option>
          <option value="approved">approved</option>
          <option value="executed">executed</option>
          <option value="unknown">unknown</option>
        </select>
      </div>

      <Button @click="reload" :loading="operationsQuery.isFetching.value">刷新</Button>
    </div>

    <p v-if="scope === 'approvable'" class="sr-banner" role="status">
      此范围由服务端下推筛选（待审批 + 当前岗位有审批资格 + 非本人 + 未过期），
      不是本页删行得到的。
    </p>

    <States v-if="operationsQuery.isPending.value" kind="loading" title="正在加载运维操作…" />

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
      v-else-if="operations.length === 0"
      kind="empty"
      title="没有匹配的运维操作"
      description="换一个可见范围或状态筛选；发起申请请到「租户」页。"
    />

    <div v-else class="sr-stack">
      <div class="sr-table-wrap">
        <table class="sr-table">
          <caption class="sr-visually-hidden">运维操作列表</caption>
          <thead>
            <tr>
              <th scope="col">操作</th>
              <th scope="col">动作 / 目标</th>
              <th scope="col">状态</th>
              <th scope="col">参数 hash</th>
              <th scope="col">期限</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="op in operations" :key="op.operation_id">
              <td>
                <div class="sr-mono">{{ op.operation_id }}</div>
                <div class="sr-muted">申请人 {{ op.requester_operator_id }}</div>
                <div v-if="op.approver_operator_id" class="sr-muted">
                  审批人 {{ op.approver_operator_id }}
                </div>
              </td>
              <td>
                <div class="sr-mono">{{ op.action_key }}</div>
                <div class="sr-muted">
                  {{ op.target.resource_type }}
                  <template v-if="op.target.tenant_id"> · {{ op.target.tenant_id }}</template>
                  <template v-if="op.target.resource_id"> · {{ op.target.resource_id }}</template>
                </div>
              </td>
              <td>
                <span class="sr-tag" :class="`sr-tag--status-${op.status}`">{{ statusLabel(op.status) }}</span>
                <ul v-if="op.safe_reasons.length" class="sr-reasons">
                  <li v-for="code in op.safe_reasons" :key="code">{{ reasonHint(code) }}</li>
                </ul>
              </td>
              <td class="sr-mono" :title="op.request_hash">{{ shortHash(op.request_hash) }}</td>
              <td>{{ formatTime(op.expires_at) }}</td>
              <td>
                <div class="sr-table__actions">
                  <Button variant="primary" @click="openDetail(op.operation_id)">
                    {{ op.actions.can_approve || op.actions.can_reject ? '查看并审批' : '查看' }}
                  </Button>
                  <Button
                    :disabled="!op.actions.can_execute"
                    :disabled-reason="
                      op.actions.can_execute ? undefined : '只有原申请人、在 approved 且 MFA 有效时可发起执行'
                    "
                    @click="requestExecution(op.operation_id)"
                  >
                    发起执行
                  </Button>
                </div>
                <p v-if="op.actions.can_refresh_approval" class="sr-muted">
                  你是审批人，可在执行前刷新批准（需 5 分钟内 MFA）。
                </p>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="operationsQuery.hasNextPage.value" class="sr-row">
        <Button
          :loading="operationsQuery.isFetchingNextPage.value"
          @click="operationsQuery.fetchNextPage()"
        >
          加载更多
        </Button>
      </div>
      <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
    </div>

    <Dialog :open="dialogOpen" title="操作详情与审批" @update:open="closeDetail">
      <div class="sr-stack">
        <States v-if="detailLoading" kind="loading" title="正在加载操作详情…" />
        <p v-else-if="detailError" class="sr-banner sr-banner--danger" role="alert">{{ detailError }}</p>

        <template v-else-if="detail">
          <dl class="sr-dl">
            <dt>操作号</dt>
            <dd class="sr-mono">{{ detail.operation_id }}</dd>
            <dt>动作</dt>
            <dd class="sr-mono">{{ detail.action_key }}</dd>
            <dt>状态</dt>
            <dd>
              <span class="sr-tag" :class="`sr-tag--status-${detail.status}`">{{ statusLabel(detail.status) }}</span>
            </dd>
            <dt>申请人 / 审批人</dt>
            <dd>{{ detail.requester_operator_id }} / {{ detail.approver_operator_id ?? '—' }}</dd>
            <dt>参数 hash</dt>
            <dd class="sr-mono">{{ detail.request_preview?.request_hash ?? detail.request_hash }}</dd>
            <dt>期限</dt>
            <dd>{{ formatTime(detail.expires_at) }}</dd>
          </dl>

          <section class="sr-card" aria-labelledby="preview-title">
            <h2 id="preview-title" class="sr-card__title">参数预览（已注册字段）</h2>
            <p v-if="previewFields.length === 0" class="sr-muted">
              没有可回显的标量参数；敏感字段只以「存在」表示，不以 hash 冒充看过参数。
            </p>
            <dl v-else class="sr-dl">
              <template v-for="field in previewFields" :key="field.key">
                <dt>{{ field.key }}</dt>
                <dd class="sr-mono">{{ field.value === null ? 'null' : field.value }}</dd>
              </template>
            </dl>
          </section>

          <!-- unknown：只核对，不重发 -->
          <p v-if="detail.status === 'unknown'" class="sr-banner sr-banner--warning" role="alert">
            上次执行结果未知。请按 command/审计核对真实结果，<strong>不要重新发起</strong>
            ——重新发起可能产生第二笔副作用。
          </p>

          <p v-if="detail.result_summary" class="sr-banner" role="status">
            结果摘要：<code>{{ JSON.stringify(detail.result_summary) }}</code>
          </p>

          <p v-if="actionNotice" class="sr-banner sr-banner--success" role="status">{{ actionNotice }}</p>
          <p v-if="actionError" class="sr-banner sr-banner--danger" role="alert">
            {{ actionError }}
            <template v-if="actionTrace">（追踪编号 <code>{{ actionTrace }}</code>）</template>
          </p>

          <!-- 拒绝原因码：只有拒绝时出现 -->
          <div v-if="rejecting" class="sr-field">
            <label class="sr-field__label" for="reject-reason">拒绝原因码</label>
            <select id="reject-reason" v-model="rejectReason" class="sr-select">
              <option value="">请选择</option>
              <option v-for="code in rejectReasonOptions" :key="code" :value="code">{{ code }}</option>
            </select>
            <p class="sr-field__hint">原因码写入审计；拒绝后该操作不可再批准。</p>
          </div>
        </template>
      </div>

      <template #footer>
        <Button :disabled="acting" @click="closeDetail">关闭</Button>
        <template v-if="detail">
          <Button
            :disabled="!detail.actions.can_reject || acting"
            :disabled-reason="detail.actions.can_reject ? undefined : '服务端未给出可拒绝提示（岗位/本人/MFA/状态不满足）'"
            @click="rejecting ? decide('reject') : (rejecting = true)"
          >
            {{ rejecting ? '确认拒绝' : '拒绝' }}
          </Button>
          <Button
            variant="primary"
            :disabled="!detail.actions.can_approve || acting"
            :disabled-reason="detail.actions.can_approve ? undefined : '服务端未给出可批准提示（岗位/本人/MFA/状态不满足）'"
            :loading="acting"
            @click="decide('approve')"
          >
            批准
          </Button>
        </template>
      </template>
    </Dialog>
  </div>
</template>
