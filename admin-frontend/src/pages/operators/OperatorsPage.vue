<script setup lang="ts">
/**
 * AD-006 平台工作人员（MG-04）。
 *
 * ## 只读目录，不含 IdP 标识
 *
 * `admin_routes.py` 的 OperatorSummary 刻意只有「operator_id / display_name /
 * role_codes / status / permission_version / revision / last_login_at /
 * created_at」，**没有 issuer/subject/token**（`27` §14.4：人员标识只在
 * operator.bind 的批准详情里可读）。本页不多显示一个字段。
 *
 * ## 为什么没有「新建人员」按钮
 *
 * `23` §12 AD-006：「平台工作人员岗位/状态申请；**不自助注册**」。
 * 岗位变更走 MG-09 的 `operator.bind/set_roles/suspend`（第二人审批）。
 * 本页提供两个**申请**入口（不是直接改）：
 * - `operator.bind`：新建/绑定一个 IdP 主体（issuer+subject 只能按工单填）；
 * - `operator.set_roles`：给已有人员换岗位。`expected_revision` 取该行
 *   `revision` 并**只读预填**（用户不该也不能改 CAS 版本）。
 *
 * 历史：`operator.set_roles` 曾被硬阻断——当时 MG-04 真的不返回 `revision`，
 * 让人手填等于让他编一个。后端补齐后解除；`./gaps.ts` 的文案保留，
 * 作为「下一次契约缺字段时怎么写出口」的模板。
 *
 * ## role_codes 只用于展示
 *
 * 岗位码（A/O/F/R）不是权限结论；能否读取某页由 capabilities 决定，
 * 能否审批由每条 operation 的 actions 决定。这里加一列「岗位」是为了让人
 * 看懂目录，不是为了让前端据此判断权限。
 */
import { computed, ref } from 'vue'
import { useInfiniteQuery } from '@tanstack/vue-query'

import { useAdminSessionStore } from '@/app/providers/admin-session'
import { adminQueryKey } from '@/app/providers/query'
import { api, ENDPOINTS } from '@/app/providers/http'
import { ApiError, describeAdminError } from '@/shared/api/errors'
import type { OperatorSummary, OperationView, Page } from '@/shared/api/types'
import ApplyOperationDialog from '@/features/apply-operation/ApplyOperationDialog.vue'
import type { ApplyTarget, FieldSpec } from '@/features/apply-operation/types'
import {
  PLATFORM_ROLE_CODES,
  PLATFORM_ROLE_LABELS,
  PLATFORM_ROLE_NOTES,
} from '@/shared/contracts/console-catalog'
import type { PlatformRoleCode } from '@/shared/contracts/console-catalog'
import { SET_ROLES_BLOCKED_REASON } from './gaps'
import Button from '@/shared/ui/Button/Button.vue'
import States from '@/shared/ui/States/States.vue'

const PAGE_SIZE = 20

const session = useAdminSessionStore()

const operatorsQuery = useInfiniteQuery({
  queryKey: computed(() => adminQueryKey(session.state.operatorId, 'operators')),
  queryFn: ({ pageParam }) =>
    api.get<Page<OperatorSummary>>(ENDPOINTS.operators, {
      query: { limit: PAGE_SIZE, cursor: pageParam },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (last) => last.next_cursor,
  enabled: computed(() => session.isAuthenticated),
})

const operators = computed(() =>
  (operatorsQuery.data.value?.pages ?? []).flatMap((page) => page.items),
)

const error = computed(() => {
  const value = operatorsQuery.error.value
  return value instanceof ApiError ? value : null
})

function formatTime(value: string | null): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false })
}

function statusClass(status: string): string {
  return status === 'active' ? 'sr-tag--status-executed' : 'sr-tag--status-failed'
}

// ---------------------------------------------------------------------------
// 岗位申请（MG-09：operator.bind / operator.set_roles）
// ---------------------------------------------------------------------------

type OperatorApplyMode = 'bind' | 'set_roles'

const applyMode = ref<OperatorApplyMode | null>(null)
const applyRow = ref<OperatorSummary | null>(null)

/**
 * 岗位多选：选项**只能**来自后端注册的四岗位。
 * 自由输入一个 `platform_root` 就打到闸门上了（后端 422），但更重要的是
 * 审批人看到的会是一条长得和正常申请一样的提权请求。
 */
const roleField: FieldSpec = {
  name: 'role_codes',
  label: '岗位（多选，仅限已注册四岗位）',
  required: true,
  kind: 'multiselect',
  options: PLATFORM_ROLE_CODES,
  optionLabels: PLATFORM_ROLE_LABELS,
  optionNotes: PLATFORM_ROLE_NOTES,
  hint: '至少选一项。岗位是「申请内容」，批准要另一位不同的人员（MG-11 双人复核）；这里不接受自造岗位。',
}

const reasonField: FieldSpec = {
  name: 'reason_code',
  label: '原因码（注册安全码）',
  required: true,
  ascii: true,
  maxLength: 64,
  hint: '仅可打印 ASCII，≤64 字符，如 ROLE_CHANGE。',
}

const evidenceField: FieldSpec = {
  name: 'evidence_ref',
  label: '证据引用 evidence_ref（可选）',
  required: false,
  hint: '工单号/审批单号等可追溯引用；建议填，便于审批人核对。',
}

const bindFields: readonly FieldSpec[] = [
  {
    name: 'issuer',
    label: 'IdP 签发方 issuer',
    required: true,
    hint: '必须是固定受信签发方。MG-04 目录刻意不返回 issuer，只能按工单如实填写。',
  },
  {
    name: 'subject',
    label: 'IdP 主体 subject（精确 ID）',
    required: true,
    hint: '按精确 ID 绑定，不能按姓名/邮箱同名匹配（`27` §14.4）。',
  },
  { name: 'display_name', label: '显示名', required: true },
  roleField,
  reasonField,
  evidenceField,
]

const setRolesFields: readonly FieldSpec[] = [
  {
    name: 'expected_revision',
    label: '期望修订号（服务端返回）',
    required: true,
    readonly: true,
    hint: '取自该人员的行 revision；不可手改。',
  },
  roleField,
  reasonField,
  evidenceField,
]

/**
 * 至少要保住两名可用 A（`27:248`「保至少两名可用A」）。
 * 后端仍会校验；这里只把这条约束写在人眼前。
 */
const applyTitle = computed(() =>
  applyMode.value === 'set_roles' ? '申请变更人员岗位' : '申请绑定平台身份',
)

const applyTarget = computed<ApplyTarget>(() => {
  if (applyMode.value === 'set_roles' && applyRow.value) {
    return { resource_type: 'platform_operator', resource_id: applyRow.value.operator_id }
  }
  // operator.bind 是新建动作：resource_id 必须省略（服务端生成，否则重放 hash 不同）
  return { resource_type: 'platform_operator' }
})

const applyActionKey = computed(() =>
  applyMode.value === 'set_roles' ? 'operator.set_roles' : 'operator.bind',
)

/**
 * `operator.set_roles` 的 `expected_revision` 取自该人员的**行 revision**
 * （MG-04 `OperatorSummary.revision`，`31:269`）。
 *
 * 预填 + 只读：CAS 版本是「我看到的那一版」，用户不该也不能改；
 * 让他改就是让他编一个后端会当成另一份意图的值。留空也不行——
 * 留空等于把缺字段藏成 422。
 */
const applyInitial = computed<Record<string, string> | undefined>(() => {
  const row = applyRow.value
  if (applyMode.value !== 'set_roles' || row === null) {
    return undefined
  }
  return row.revision ? { expected_revision: row.revision } : undefined
})

/**
 * 阻断出口：**只在拿不到行 revision 时**才挡。
 *
 * 后端补齐后正常路径取得到值，就不该无理由禁提交；但旧数据/旧后端仍可能
 * 返回空，那时挡住的理由必须是人话（缺哪个字段、谁补、补完解除）——
 * 不能退化成「暂不可用」，更不能让用户手填一个他不知道的 CAS 值。
 */
const applyBlockedReason = computed<string | undefined>(() => {
  if (applyMode.value !== 'set_roles') {
    return undefined
  }
  return applyInitial.value === undefined ? SET_ROLES_BLOCKED_REASON : undefined
})

const applyIntro = computed(() =>
  applyMode.value === 'set_roles'
    ? '岗位变更需另一位平台管理员审批（MG-11，不能自批）。'
    : '绑定后该人员按所选岗位获得能力；绑定本身也要另一位管理员审批。',
)

function openBind() {
  applyMode.value = 'bind'
  applyRow.value = null
}

function openSetRoles(row: OperatorSummary) {
  applyMode.value = 'set_roles'
  applyRow.value = row
}

function onApplied(_operation: OperationView) {
  void operatorsQuery.refetch()
}
</script>

<template>
  <div class="sr-stack">
    <header>
      <h1>平台工作人员</h1>
      <p class="sr-muted">
        MG-04 最小身份/岗位/状态摘要：不含 IdP token、issuer 或 subject。
        岗位变更走 MG-09 受审操作（第二人审批），本页不提供自助注册或直接改。
      </p>
    </header>

    <p class="sr-banner" role="status">
      岗位变更不在这里直接改：走 MG-09 受审操作（<code>operator.bind</code> /
      <code>operator.set_roles</code> / <code>operator.suspend</code>），
      需另一位平台管理员审批（MG-11 双人复核），不能自批。
      账号停用（<code>operator.suspend</code>）同样要求行 revision：MG-04 现已返回，
      但停用是「把人挡在门外」的不可逆方向，本页仍不提供入口——避免误触后在
      无人能登录的情况下需要人工改库恢复。
    </p>

    <div class="sr-toolbar">
      <Button :loading="operatorsQuery.isFetching.value" @click="operatorsQuery.refetch()">
        刷新
      </Button>
      <Button variant="primary" @click="openBind">申请绑定平台身份</Button>
    </div>

    <States v-if="operatorsQuery.isPending.value" kind="loading" title="正在加载平台人员…" />

    <States
      v-else-if="error"
      kind="error"
      :title="describeAdminError(error)"
      :description="`error=${error.code}${error.reason ? ` / reason=${error.reason}` : ''}`"
      :trace-id="error.traceId"
      retryable
      @retry="operatorsQuery.refetch()"
    />

    <States
      v-else-if="operators.length === 0"
      kind="empty"
      title="没有平台工作人员"
      description="目录为空说明还没有绑定任何平台身份；绑定需走 operator.bind 审批。"
    />

    <div v-else class="sr-stack">
      <div class="sr-table-wrap">
        <table class="sr-table">
          <caption class="sr-visually-hidden">平台工作人员目录</caption>
          <thead>
            <tr>
              <th scope="col">操作者</th>
              <th scope="col">名称</th>
              <th scope="col">岗位</th>
              <th scope="col">状态</th>
              <th scope="col">权限版本</th>
              <th scope="col">最近登录</th>
              <th scope="col">创建时间</th>
              <th scope="col">申请</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="operator in operators" :key="operator.operator_id">
              <td class="sr-mono">{{ operator.operator_id }}</td>
              <td>{{ operator.display_name || '—' }}</td>
              <td>
                <ul v-if="operator.role_codes.length" class="sr-tags">
                  <li v-for="code in operator.role_codes" :key="code">
                    <span class="sr-tag" :title="code">{{
                      PLATFORM_ROLE_LABELS[code as PlatformRoleCode] ?? code
                    }}</span>
                  </li>
                </ul>
                <span v-else class="sr-muted">未分配</span>
              </td>
              <td>
                <span class="sr-tag" :class="statusClass(operator.status)">{{ operator.status }}</span>
              </td>
              <td class="sr-mono">{{ operator.permission_version }}</td>
              <td>{{ formatTime(operator.last_login_at) }}</td>
              <td>{{ formatTime(operator.created_at) }}</td>
              <td>
                <Button @click="openSetRoles(operator)">申请变更岗位</Button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="operatorsQuery.hasNextPage.value" class="sr-row">
        <Button
          :loading="operatorsQuery.isFetchingNextPage.value"
          @click="operatorsQuery.fetchNextPage()"
        >
          加载更多
        </Button>
      </div>
      <p v-else class="sr-muted">已到末页（游标分页，不提供总数）。</p>
    </div>

    <ApplyOperationDialog
      :open="applyMode !== null"
      :title="applyTitle"
      :action-key="applyActionKey"
      :target="applyTarget"
      :fields="applyMode === 'set_roles' ? setRolesFields : bindFields"
      :initial="applyInitial"
      :intro="applyIntro"
      :blocked-reason="applyBlockedReason"
      @update:open="(open) => { if (!open) applyMode = null }"
      @applied="onApplied"
      @conflict="operatorsQuery.refetch()"
    />
  </div>
</template>
