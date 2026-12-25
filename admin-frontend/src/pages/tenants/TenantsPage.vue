<script setup lang="ts">
/**
 * AD-002 租户页（MG-05）。
 *
 * ## 只做「摘要 + 受控申请」，不直接改租户
 *
 * `23` §12 AD-002：「租户摘要/受控开通启停申请」。所以这里是
 * `POST /admin-api/v1/operations` 发起 `tenant.create/suspend/resume`，
 * **不是** PATCH 租户行——开通/停用必须走第二人审批（`27` §14.2）。
 * 申请成功后页面只显示操作号与状态，真正生效在 /operations 里审批通过后。
 *
 * ## 为什么前端不判断「我能不能申请」
 *
 * 岗位（O/A/F/R）、MFA 新鲜度、操作期限都由服务端算。前端复制一份判断
 * 只会在岗位调整/MFA 超窗后与后端漂移——所以按钮始终可点，提交由服务端
 * 返回 `AUTH_SCOPE_MISSING` / `AUTH_MFA_REQUIRED`，页面按 reason 提示该找谁。
 *
 * ## expected_revision 取自列表的 `revision`
 *
 * MG-05 的 TenantSummary 已返回 `revision`（行修订号，与客户侧同源，十进制字符串），
 * 停用/恢复原样填入 `expected_revision`（不 `Number()`，`31:8` §1）。
 * **不让操作者手填**：手填等于允许提交一个猜的版本号，既会 CAS 失败，
 * 也可能批准到错误的对象状态上。
 */
import { computed, reactive, ref } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import { parseRevisionOrNull } from '@/shared/api/revision'
import { REASON } from '@/shared/api/types'
import type { OperationView, Page, TenantSummary } from '@/shared/api/types'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import States from '@/shared/ui/States/States.vue'

const PAGE_SIZE = 20

const session = useAdminSessionStore()

const statusFilter = ref<string>('')

const tenantsQuery = useInfiniteQuery({
  queryKey: computed(() => adminQueryKey(session.state.operatorId, 'tenants', statusFilter.value)),
  queryFn: ({ pageParam }) =>
    api.get<Page<TenantSummary>>(ENDPOINTS.tenants, {
      query: { status: statusFilter.value, limit: PAGE_SIZE, cursor: pageParam },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated),
})

const tenants = computed(() =>
  (tenantsQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)

const listError = computed(() => {
  const value = tenantsQuery.error.value
  return value instanceof ApiError ? value : null
})

function reloadList() {
  void tenantsQuery.refetch()
}

// ---------------------------------------------------------------------------
// 受控申请
// ---------------------------------------------------------------------------

type ApplyAction = 'tenant.create' | 'tenant.suspend' | 'tenant.resume'

interface ApplyForm {
  name: string
  initialWorkspaceName: string
  reasonCode: string
}

const applyAction = ref<ApplyAction | null>(null)
/** 被操作的目标租户（停用/恢复用；create 没有目标对象）。 */
const targetTenant = ref<TenantSummary | null>(null)
const form = reactive<ApplyForm>({
  name: '',
  initialWorkspaceName: '',
  reasonCode: '',
})
const submitting = ref(false)
const submitError = ref<string | null>(null)
const submitTrace = ref<string | null>(null)
const submitResult = ref<OperationView | null>(null)
const fieldIssues = ref<Record<string, string>>({})
/**
 * CAS 冲突（409 REVISION_CONFLICT）：列表里的 revision 已被他人改掉。
 * 手填版本号没有意义（用户不可能知道正确值），正确出路只有「刷新后重试」，
 * 所以这里不提供重试原参数，只给刷新入口。
 */
const conflict = ref(false)

const ACTION_LABEL: Record<ApplyAction, string> = {
  'tenant.create': '申请开通租户',
  'tenant.suspend': '申请停用租户',
  'tenant.resume': '申请恢复租户',
}

const dialogTitle = computed(() => (applyAction.value ? ACTION_LABEL[applyAction.value] : '受控申请'))

function resetForm(action: ApplyAction, tenant?: TenantSummary) {
  applyAction.value = action
  targetTenant.value = tenant ?? null
  form.name = ''
  form.initialWorkspaceName = ''
  form.reasonCode = ''
  submitError.value = null
  submitTrace.value = null
  submitResult.value = null
  fieldIssues.value = {}
  conflict.value = false
}

/** 冲突后的唯一出路：关掉对话框、重取列表拿到新 revision，再重新发起。 */
function refreshAfterConflict() {
  conflict.value = false
  applyAction.value = null
  void tenantsQuery.refetch()
}

function closeDialog() {
  if (submitting.value) {
    return
  }
  applyAction.value = null
}

function validate(): boolean {
  const issues: Record<string, string> = {}
  const reason = form.reasonCode.trim()
  if (!reason) {
    issues.reasonCode = '必须填写原因码（审计需要）'
  } else if (!/^[\x20-\x7E]+$/.test(reason)) {
    // 后端只校验格式（31 §687：≤64 可打印 ASCII），不校验值域；
    // 中文原因码会在提交时 422，这里提前拦下
    issues.reasonCode = '仅接受可打印 ASCII，如 CUSTOMER_REQUEST'
  } else if (reason.length > 64) {
    issues.reasonCode = '原因码不超过 64 个字符'
  }
  if (applyAction.value === 'tenant.create') {
    if (!form.name.trim()) {
      issues.name = '必须填写租户名称'
    }
    if (!form.initialWorkspaceName.trim()) {
      issues.initialWorkspaceName = '必须填写初始工作空间名称'
    }
  } else if (!targetTenant.value) {
    issues.target = '请从列表中选择要操作的租户'
  } else if (parseRevisionOrNull(targetTenant.value.revision) === null) {
    // 列表 revision 是 CAS 的 expected_revision 唯一来源：非法就不提交，刷新后重试
    issues.target = '目标租户的修订号不是合法的正十进制字符串，请刷新列表后重试'
  }
  fieldIssues.value = issues
  return Object.keys(issues).length === 0
}

async function submitApply() {
  if (!applyAction.value || !validate()) {
    return
  }
  const action = applyAction.value
  const tenant = targetTenant.value
  submitting.value = true
  submitError.value = null
  submitTrace.value = null
  try {
    /**
     * tenant.create：新租户 ID **由服务端生成**（`31` §18.4「新建 ID 服务端生成、
     * 重放从原回执取」），所以 `resource_id` 与 `tenant_id` 都省略——
     * 让客户端先造一个 ID 再交给服务端，恰恰是契约禁止的。
     */
    const isCreate = action === 'tenant.create'
    const parameters = isCreate
      ? {
          name: form.name.trim(),
          initial_workspace_name: form.initialWorkspaceName.trim(),
          reason_code: form.reasonCode.trim(),
        }
      : {
          // 目标已存在：expected_revision 直接取列表的行修订号，不手填
          expected_revision: tenant?.revision ?? '',
          reason_code: form.reasonCode.trim(),
        }

    const created = await api.post<OperationView>(
      ENDPOINTS.operations,
      {
        action_key: action,
        target: isCreate
          ? { resource_type: 'tenant' }
          : {
              resource_type: 'tenant',
              resource_id: tenant?.tenant_id,
              tenant_id: tenant?.tenant_id,
            },
        parameters,
      },
      // 一次业务意图一个键：用户重试时不能换键，否则会生成第二条操作
      { idempotencyKey: true },
    )
    submitResult.value = created
    // 操作不是「已生效」：刷新列表也不会变状态（生效要靠审批）
    void tenantsQuery.refetch()
  } catch (error) {
    if (error instanceof ApiError) {
      // 409 冲突单独说明：不是「权限不足」，也不该让用户反复改同一个版本号
      conflict.value = error.reason === REASON.revisionConflict
      submitError.value = conflict.value
        ? '该租户状态已被他人变更（reason=REVISION_CONFLICT），请刷新列表后重试'
        : describeAdminError(error)
      submitTrace.value = error.traceId || null
    } else {
      submitError.value = '申请未完成，请稍后重试'
    }
  } finally {
    submitting.value = false
  }
}

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>租户</h1>
      <p class="sr-muted">
        MG-05 平台范围租户摘要（无客户正文）。开通/停用/恢复是<strong>受控申请</strong>，
        提交后进入待审批，不会立即改变租户状态。
      </p>
    </header>

    <div class="sr-toolbar">
      <div class="sr-field">
        <label class="sr-field__label" for="tenant-status">状态筛选</label>
        <select id="tenant-status" v-model="statusFilter" class="sr-select">
          <option value="">全部</option>
          <option value="active">active</option>
          <option value="suspended">suspended</option>
          <option value="pending">pending</option>
        </select>
      </div>
      <Button @click="reloadList" :loading="tenantsQuery.isFetching.value">刷新</Button>
      <Button variant="primary" @click="resetForm('tenant.create')">申请开通租户</Button>
    </div>

    <States v-if="tenantsQuery.isPending.value" kind="loading" title="正在加载租户摘要…" />

    <States
      v-else-if="listError"
      kind="error"
      :title="describeAdminError(listError)"
      :description="`error=${listError.code}${listError.reason ? ` / reason=${listError.reason}` : ''}`"
      :trace-id="listError.traceId"
      retryable
      @retry="reloadList"
    />

    <States
      v-else-if="tenants.length === 0"
      kind="empty"
      title="没有匹配的租户"
      description="换一个状态筛选，或先提交一份开通申请。"
    />

    <div v-else class="sr-stack">
      <div class="sr-table-wrap">
        <table class="sr-table">
          <caption class="sr-visually-hidden">平台租户摘要列表</caption>
          <thead>
            <tr>
              <th scope="col">租户</th>
              <th scope="col">名称</th>
              <th scope="col">状态</th>
              <th scope="col">修订号</th>
              <th scope="col">设置版本</th>
              <th scope="col">创建时间</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="tenant in tenants" :key="tenant.tenant_id">
              <td class="sr-mono">{{ tenant.tenant_id }}</td>
              <td>{{ tenant.name }}</td>
              <td>
                <span class="sr-tag">{{ tenant.status }}</span>
              </td>
              <td class="sr-mono">{{ tenant.revision }}</td>
              <td class="sr-mono">{{ tenant.settings_version }}</td>
              <td>{{ formatTime(tenant.created_at) }}</td>
              <td>
                <div class="sr-table__actions">
                  <Button @click="resetForm('tenant.suspend', tenant)">申请停用</Button>
                  <Button @click="resetForm('tenant.resume', tenant)">申请恢复</Button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="tenantsQuery.hasNextPage.value" class="sr-row">
        <Button
          :loading="tenantsQuery.isFetchingNextPage.value"
          @click="tenantsQuery.fetchNextPage()"
        >
          加载更多
        </Button>
      </div>
      <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
    </div>

    <!-- 受控申请对话框 -->
    <Dialog :open="applyAction !== null" :title="dialogTitle" @update:open="closeDialog">
      <div class="sr-stack">
        <p class="sr-muted">
          提交后状态为 <code>pending_approval</code>，需另一位有资格的人员审批（不能自批）。
          岗位与 MFA 由服务端校验。
        </p>

        <p v-if="!session.state.mfaWithinWindow" class="sr-banner sr-banner--warning" role="status">
          本次后台会话的 MFA 已超出 5 分钟窗口，提交可能被拒绝（AUTH_MFA_REQUIRED）。
          如需继续，请重新完成平台身份验证。
        </p>

        <div v-if="submitResult" class="sr-banner sr-banner--success" role="status">
          <div>
            <p style="margin: 0">已提交申请：操作号 <code>{{ submitResult.operation_id }}</code>，状态 <code>{{ submitResult.status }}</code>。</p>
            <p class="sr-muted" style="margin: 0">
              请到「运维操作」查看参数与审批；在此之前租户状态未改变。
            </p>
            <p v-if="applyAction === 'tenant.create'" class="sr-muted" style="margin: 0">
              租户标识由服务端生成；审批执行后从操作回执/审计中取得。
            </p>
          </div>
        </div>

        <div v-else class="sr-stack">
          <template v-if="applyAction === 'tenant.create'">
            <p class="sr-field__hint">
              新租户 ID 由服务端生成（`31` §18.4），无需填写；申请表只带名称与初始工作空间。
            </p>

            <div class="sr-field">
              <label class="sr-field__label" for="f-name">租户名称</label>
              <input id="f-name" v-model="form.name" class="sr-input" :disabled="submitting" />
              <p v-if="fieldIssues.name" class="sr-field__error">{{ fieldIssues.name }}</p>
            </div>

            <div class="sr-field">
              <label class="sr-field__label" for="f-ws">初始工作空间名称</label>
              <input
                id="f-ws"
                v-model="form.initialWorkspaceName"
                class="sr-input"
                :disabled="submitting"
              />
              <p v-if="fieldIssues.initialWorkspaceName" class="sr-field__error">
                {{ fieldIssues.initialWorkspaceName }}
              </p>
            </div>
          </template>

          <div v-else-if="targetTenant" class="sr-banner" role="status">
            目标租户：<code>{{ targetTenant.tenant_id }}</code>（{{ targetTenant.name }}），
            修订号 <code>{{ targetTenant.revision }}</code> 将作为 <code>expected_revision</code>
            提交，用于乐观锁。
            <span v-if="fieldIssues.target" class="sr-field__error">{{ fieldIssues.target }}</span>
          </div>

          <div class="sr-field">
            <label class="sr-field__label" for="f-reason">原因码（注册安全码）</label>
            <input
              id="f-reason"
              v-model="form.reasonCode"
              class="sr-input"
              maxlength="64"
              :disabled="submitting"
            />
            <p v-if="fieldIssues.reasonCode" class="sr-field__error">{{ fieldIssues.reasonCode }}</p>
            <p v-else class="sr-field__hint">
              写入审计；仅可打印 ASCII、≤64 字符（如 CUSTOMER_REQUEST）。
            </p>
          </div>

          <div v-if="submitError" class="sr-banner sr-banner--danger" role="alert">
            <div class="sr-stack" style="gap: var(--sr-space-2)">
              <p style="margin: 0">
                {{ submitError }}
                <template v-if="submitTrace">（追踪编号 <code>{{ submitTrace }}</code>）</template>
              </p>
              <!-- 冲突只能靠刷新拿新 revision；重试同一份参数必然再 409 -->
              <div v-if="conflict">
                <Button @click="refreshAfterConflict">刷新列表并关闭</Button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <Button v-if="submitResult" variant="primary" @click="closeDialog">关闭</Button>
        <template v-else>
          <Button :disabled="submitting" @click="closeDialog">取消</Button>
          <Button variant="primary" :loading="submitting" @click="submitApply">提交申请</Button>
        </template>
      </template>
    </Dialog>
  </div>
</template>
