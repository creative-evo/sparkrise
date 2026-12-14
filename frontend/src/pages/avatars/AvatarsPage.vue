<script setup lang="ts">
/**
 * P-006 数字人（`03` AS-19 / AS-20）。
 *
 * 两条关键差异都写在界面上：
 * 1. **独立资源**：数字人不混入 `asset_type`，所以本页不导入素材类型/素材筛选，
 *    只用 `/api/v1/asset/avatars`。
 * 2. **`auth_expire` 必填且显眼**：肖像权有失效日，不允许「永久授权」。
 *    列表把到期日放在独立列 + 过期行整行标红 + 顶部汇总，不藏进详情。
 *
 * 退役（`AS-20`）有活跃引用时后端 409，本页把 409 翻译成两句人话：
 * 「仍被活跃引用」+「确认强制退役后产物重跑会缺参数」。已消费的参数快照始终保留。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { useInfiniteQuery, useMutation, useQuery } from '@tanstack/vue-query'

import { api } from '@/app/providers/http'
import { useContextStore } from '@/app/providers/context'
import { useSessionStore } from '@/app/providers/session'
import { scopedQueryKey } from '@/app/providers/query'
import { ApiError, toApiError } from '@/shared/api/errors'
import type {
  AvatarCreateRequest,
  AvatarPatchRequest,
  AvatarRetiredView,
  AvatarView,
  BusinessNodeView,
  Page,
} from '@/shared/api/types'
import { formatDateTime } from '@/shared/lib/dates'
import States from '@/shared/ui/States/States.vue'
import Button from '@/shared/ui/Button/Button.vue'
import Dialog from '@/shared/ui/Dialog/Dialog.vue'
import {
  authExpiryState,
  emptyAvatarDraft,
  isAvatarDraftDirty,
  nextPageCursor,
  toAvatarCreateRequest,
  toIsoWithTimezone,
  validateAvatarDraft,
} from './avatarRules'
import type { AvatarDraft, FieldErrors } from './avatarRules'

const AVATARS_PATH = '/api/v1/asset/avatars'
const BUSINESS_NODES_PATH = '/api/v1/asset/business-nodes'
const DIRTY_KEY = 'avatar-draft'

const session = useSessionStore()
const context = useContextStore()

const libraryId = computed(() => session.libraryId)
const canManage = computed(() => session.hasCapability('asset_manage'))

/** 临期筛选：后端 `within_days` 回答「谁快过期了」，全量列表回答不了。 */
const withinDays = ref<'' | 30 | 90>('')

const listQuery = useInfiniteQuery({
  queryKey: computed(() =>
    scopedQueryKey(context.scopeKey, 'asset', 'avatars', libraryId.value, withinDays.value),
  ),
  queryFn: ({ pageParam }) =>
    api.get<Page<AvatarView>>(AVATARS_PATH, {
      query: {
        library_id: libraryId.value,
        within_days: withinDays.value === '' ? undefined : withinDays.value,
        cursor: pageParam,
        limit: 20,
      },
    }),
  initialPageParam: null as string | null,
  getNextPageParam: (lastPage) => nextPageCursor(lastPage),
  enabled: computed(() => Boolean(libraryId.value)),
})

const rows = computed(() => listQuery.data.value?.pages.flatMap((page) => page.items) ?? [])
const listError = computed(() => {
  const value = listQuery.error.value
  return value instanceof ApiError ? value : null
})

const expiryById = computed(() => {
  const map = new Map<string, ReturnType<typeof authExpiryState>>()
  for (const row of rows.value) {
    map.set(row.avatar_id, authExpiryState(row.auth_expire))
  }
  return map
})
const expiredRows = computed(() =>
  rows.value.filter((row) => expiryById.value.get(row.avatar_id)?.level === 'expired'),
)
const expiringRows = computed(() =>
  rows.value.filter((row) => expiryById.value.get(row.avatar_id)?.level === 'expiring'),
)

const notice = ref<string | null>(null)

// ---- 新建 ----
const createOpen = ref(false)
const draft = reactive<AvatarDraft>(emptyAvatarDraft())
const createErrors = ref<FieldErrors>({})
const createFailure = ref<ApiError | null>(null)

const nodesQuery = useQuery({
  queryKey: computed(() => scopedQueryKey(context.scopeKey, 'asset', 'business-nodes', libraryId.value)),
  queryFn: () =>
    api.get<Page<BusinessNodeView>>(BUSINESS_NODES_PATH, {
      query: { library_id: libraryId.value, limit: 100 },
    }),
  enabled: computed(() => createOpen.value && Boolean(libraryId.value)),
})

const nodesError = computed(() => {
  const value = nodesQuery.error.value
  return value instanceof ApiError ? `${value.message}（${value.code}）` : null
})

const isDirty = computed(() => createOpen.value && isAvatarDraftDirty(draft))

onMounted(() => context.registerDirty(DIRTY_KEY, () => isDirty.value))
onBeforeUnmount(() => context.unregisterDirty(DIRTY_KEY))
onBeforeRouteLeave(() => {
  if (!isDirty.value) {
    return true
  }
  return window.confirm('数字人新建表单还有未提交的内容，离开会丢失。继续吗？')
})

function openCreate() {
  Object.assign(draft, emptyAvatarDraft())
  createErrors.value = {}
  createFailure.value = null
  createOpen.value = true
}

const createMutation = useMutation({
  mutationFn: (body: AvatarCreateRequest) =>
    api.post<AvatarView>(AVATARS_PATH, body, {
      query: { library_id: libraryId.value },
      idempotencyKey: true,
    }),
  onSuccess: async () => {
    notice.value = '已创建数字人档案；相同参数重复提交会复用已有记录（params_hash 幂等）。'
    createOpen.value = false
    Object.assign(draft, emptyAvatarDraft())
    await listQuery.refetch()
  },
  onError: (error) => {
    createFailure.value = toApiError(error)
  },
})

function submitCreate() {
  const errors = validateAvatarDraft(draft)
  createErrors.value = errors
  if (Object.keys(errors).length > 0) {
    return
  }
  createMutation.mutate(toAvatarCreateRequest(draft))
}

// ---- 改参数 / 授权期限（原地改 + If-Match）----
const editTarget = ref<AvatarView | null>(null)
const editName = ref('')
const editExpireLocal = ref('')
const editFailure = ref<ApiError | null>(null)

function openEdit(row: AvatarView) {
  editTarget.value = row
  editName.value = row.avatar_name
  editExpireLocal.value = toLocalDateTimeValue(row.auth_expire)
  editFailure.value = null
}

/** ISO（UTC）→ `<input type="datetime-local">` 需要的本地值。 */
function toLocalDateTimeValue(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return ''
  }
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

const editMutation = useMutation({
  mutationFn: (payload: { avatar_id: string; revision: number; body: Omit<AvatarPatchRequest, 'avatar_id'> }) =>
    api.patch<AvatarView>(AVATARS_PATH, { avatar_id: payload.avatar_id, ...payload.body }, {
      headers: { 'If-Match': String(payload.revision) },
      idempotencyKey: true,
    }),
  onSuccess: async () => {
    notice.value = '已更新：参数快照保留在档案里，历史产物仍可追溯。'
    editTarget.value = null
    await listQuery.refetch()
  },
  onError: (error) => {
    editFailure.value = toApiError(error)
  },
})

function submitEdit() {
  const target = editTarget.value
  if (!target) {
    return
  }
  const body: Omit<AvatarPatchRequest, 'avatar_id'> = {}
  if (editName.value.trim() && editName.value.trim() !== target.avatar_name) {
    body.avatar_name = editName.value.trim()
  }
  const iso = toIsoWithTimezone(editExpireLocal.value)
  if (iso && iso !== target.auth_expire) {
    body.auth_expire = iso
  }
  if (Object.keys(body).length === 0) {
    editFailure.value = new ApiError({ kind: 'http', message: '没有要更新的字段' })
    return
  }
  editMutation.mutate({ avatar_id: target.avatar_id, revision: target.revision, body })
}

// ---- 退役 ----
const retireTarget = ref<AvatarView | null>(null)
const retireFailure = ref<string | null>(null)
const retireBlocked = ref(false)

function openRetire(row: AvatarView) {
  retireTarget.value = row
  retireFailure.value = null
  retireBlocked.value = false
}

const retireMutation = useMutation({
  mutationFn: (payload: { avatar_id: string; confirm: boolean }) =>
    api.post<AvatarRetiredView>(
      `${AVATARS_PATH}/${payload.avatar_id}/retirement-requests`,
      { confirm: payload.confirm },
      { idempotencyKey: true },
    ),
  onSuccess: async (result) => {
    notice.value = `已退役：${result.note}`
    retireTarget.value = null
    await listQuery.refetch()
  },
  onError: (error) => {
    const apiError = toApiError(error)
    retireBlocked.value = apiError.reason === 'HIER_ACTIVE_REFERENCE'
    retireFailure.value = apiError.message
  },
})

function submitRetire(confirm = false) {
  const target = retireTarget.value
  if (!target) {
    return
  }
  retireMutation.mutate({ avatar_id: target.avatar_id, confirm })
}
</script>

<template>
  <div class="sr-page sr-stack">
    <header class="avatars__head">
      <div>
        <h1>数字人</h1>
        <p class="sr-muted">
          数字人是独立资源（不混入素材类型）。肖像授权到期日必填，过期后继续使用存在法律风险。
        </p>
      </div>
      <Button
        variant="primary"
        :disabled="!canManage || !libraryId"
        :disabled-reason="!libraryId ? '请先在左侧「当前已核验范围」面板选择素材库' : '需要素材管理能力'"
        @click="openCreate"
      >
        新建数字人
      </Button>
    </header>

    <p v-if="notice" class="sr-banner sr-banner--success" role="status">{{ notice }}</p>

    <!-- 授权到期必须显眼：这是法律风险，不是详情字段 -->
    <p v-if="expiredRows.length" class="sr-banner sr-banner--danger" role="alert">
      <strong>有 {{ expiredRows.length }} 个数字人的肖像授权已过期</strong>：
      {{ expiredRows.map((row) => row.avatar_name).join('、') }}。请立即停止使用并更新授权期限。
    </p>
    <p v-else-if="expiringRows.length" class="sr-banner sr-banner--warning" role="status">
      有 {{ expiringRows.length }} 个数字人将在 30 天内到期，请提前续期。
    </p>

    <States
      v-if="!libraryId"
      kind="empty"
      title="还没有选择素材库"
      description="数字人档案按素材库隔离。请在左侧切换到具体素材库后再查看。"
    />

    <States v-else-if="listQuery.isPending.value" kind="loading" />

    <States
      v-else-if="listError"
      kind="error"
      :title="listError.message"
      :description="`error=${listError.code}${listError.reason ? ` / reason=${listError.reason}` : ''}`"
      :trace-id="listError.traceId"
      retryable
      @retry="listQuery.refetch()"
    />

    <template v-else-if="rows.length === 0">
      <States
        kind="empty"
        :title="withinDays === '' ? '当前库还没有数字人' : `没有 ${withinDays} 天内到期的数字人`"
        :description="
          withinDays === ''
            ? '数字人提供出镜形象与参数。新建时必须填写肖像授权到期时间。'
            : '可以切换筛选查看全部数字人。'
        "
      />
      <div class="sr-row">
        <Button v-if="withinDays !== ''" @click="withinDays = ''">查看全部</Button>
        <Button v-else-if="canManage" variant="primary" @click="openCreate">新建第一个数字人</Button>
      </div>
    </template>

    <template v-else>
      <div class="sr-row avatars__filter">
        <label class="sr-field avatars__filter-field">
          <span class="sr-field__label">授权筛选</span>
          <select v-model="withinDays" class="sr-input">
            <option value="">全部</option>
            <option :value="30">30 天内到期</option>
            <option :value="90">90 天内到期</option>
          </select>
        </label>
      </div>

      <table class="avatars__table">
        <thead>
          <tr>
            <th scope="col">名称</th>
            <th scope="col">授权到期</th>
            <th scope="col">渠道</th>
            <th scope="col">状态</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in rows"
            :key="row.avatar_id"
            :class="{ 'avatars__row--expired': expiryById.get(row.avatar_id)?.level === 'expired' }"
          >
            <td>
              <span class="avatars__name">{{ row.avatar_name }}</span>
              <span class="avatars__meta">
                {{ row.params_schema_version }} · <code>{{ row.avatar_id }}</code>
              </span>
            </td>
            <td>
              <span
                class="sr-tag"
                :class="{
                  'sr-tag--expired': expiryById.get(row.avatar_id)?.level === 'expired',
                  'sr-tag--warn': expiryById.get(row.avatar_id)?.level === 'expiring',
                }"
              >
                {{ expiryById.get(row.avatar_id)?.label }}
              </span>
              <span class="avatars__meta">{{ formatDateTime(row.auth_expire) }}</span>
            </td>
            <td class="avatars__meta">{{ row.channels.length ? row.channels.join('、') : '—' }}</td>
            <td class="avatars__meta">
              {{ row.status }} / {{ row.rights_status }}
            </td>
            <td>
              <div class="sr-row">
                <Button :disabled="!canManage" disabled-reason="需要素材管理能力" @click="openEdit(row)">
                  改参数
                </Button>
                <Button
                  variant="danger"
                  :disabled="!canManage"
                  disabled-reason="需要素材管理能力"
                  @click="openRetire(row)"
                >
                  退役
                </Button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>

      <div class="sr-row">
        <Button
          :loading="listQuery.isFetchingNextPage.value"
          :disabled="!listQuery.hasNextPage.value"
          :disabled-reason="listQuery.hasNextPage.value ? undefined : '已经到最后一页'"
          @click="listQuery.fetchNextPage()"
        >
          加载更多
        </Button>
        <span class="sr-muted">已显示 {{ rows.length }} 条</span>
      </div>
    </template>

    <!-- 新建 -->
    <Dialog v-model:open="createOpen" title="新建数字人">
      <form class="avatars__form" @submit.prevent="submitCreate">
        <label class="sr-field">
          <span class="sr-field__label">所属业务节点</span>
          <select v-model="draft.business_node_id" class="sr-input">
            <option value="">请选择</option>
            <option
              v-for="node in nodesQuery.data.value?.items ?? []"
              :key="node.node_id"
              :value="node.node_id"
            >
              {{ node.display_name || node.node_id }}（{{ node.node_type_code }}）
            </option>
          </select>
          <span v-if="createErrors.business_node_id" class="sr-field__error">
            {{ createErrors.business_node_id }}
          </span>
          <span v-else-if="nodesError" class="sr-field__error">业务节点加载失败：{{ nodesError }}</span>
          <span v-else-if="(nodesQuery.data.value?.items ?? []).length === 0" class="sr-field__error">
            当前库还没有业务节点，请先在素材树中创建节点。
          </span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">数字人名称</span>
          <input v-model="draft.avatar_name" class="sr-input" type="text" maxlength="255" />
          <span v-if="createErrors.avatar_name" class="sr-field__error">{{ createErrors.avatar_name }}</span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">肖像授权到期时间（必填）</span>
          <input v-model="draft.auth_expire_local" class="sr-input" type="datetime-local" />
          <span v-if="createErrors.auth_expire_local" class="sr-field__error">
            {{ createErrors.auth_expire_local }}
          </span>
          <span v-else class="sr-muted">按本地时间选择，提交时转成带时区的 UTC，避免差 8 小时。</span>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">适用渠道（逗号分隔）</span>
          <input v-model="draft.channelsText" class="sr-input" type="text" />
        </label>

        <label class="sr-field">
          <span class="sr-field__label">版权说明</span>
          <input v-model="draft.copyright" class="sr-input" type="text" maxlength="255" />
        </label>

        <label class="sr-field">
          <span class="sr-field__label">许可状态</span>
          <select v-model="draft.rights_status" class="sr-input">
            <option value="">未确认</option>
            <option value="cleared">已确认有权使用</option>
            <option value="restricted">受限使用</option>
            <option value="expired">授权已失效</option>
          </select>
        </label>

        <label class="sr-field">
          <span class="sr-field__label">许可证据对象 ID</span>
          <input v-model="draft.license_evidence_object_id" class="sr-input" type="text" maxlength="150" />
          <span v-if="createErrors.license_evidence_object_id" class="sr-field__error">
            {{ createErrors.license_evidence_object_id }}
          </span>
        </label>

        <States
          v-if="createFailure"
          kind="error"
          :title="createFailure.message"
          :description="`error=${createFailure.code}`"
          :trace-id="createFailure.traceId"
        />
      </form>
      <template #footer>
        <Button variant="ghost" @click="createOpen = false">取消</Button>
        <Button variant="primary" :loading="createMutation.isPending.value" @click="submitCreate">
          创建
        </Button>
      </template>
    </Dialog>

    <!-- 改参数 / 授权期限 -->
    <Dialog :open="editTarget !== null" title="修改数字人" @update:open="editTarget = null">
      <form class="avatars__form" @submit.prevent="submitEdit">
        <p class="sr-muted">
          只提交改动过的字段（后端「没传」= 不改）。当前 revision：<code>{{ editTarget?.revision }}</code>
        </p>
        <label class="sr-field">
          <span class="sr-field__label">名称</span>
          <input v-model="editName" class="sr-input" type="text" maxlength="255" />
        </label>
        <label class="sr-field">
          <span class="sr-field__label">肖像授权到期时间</span>
          <input v-model="editExpireLocal" class="sr-input" type="datetime-local" />
        </label>
        <States
          v-if="editFailure"
          kind="error"
          :title="editFailure.message"
          :description="`error=${editFailure.code}${editFailure.reason ? ` / reason=${editFailure.reason}` : ''}`"
          :trace-id="editFailure.traceId"
        />
      </form>
      <template #footer>
        <Button variant="ghost" @click="editTarget = null">取消</Button>
        <Button variant="primary" :loading="editMutation.isPending.value" @click="submitEdit">
          保存
        </Button>
      </template>
    </Dialog>

    <!-- 退役 -->
    <Dialog :open="retireTarget !== null" title="退役数字人" @update:open="retireTarget = null">
      <p>
        「{{ retireTarget?.avatar_name }}」退役后不再出现在可选列表里，
        但<strong>已消费的参数快照保留</strong>——历史产物仍能回答「当时的出镜形象是谁、授权到哪天」。
      </p>
      <p v-if="retireFailure" class="sr-banner sr-banner--danger">{{ retireFailure }}</p>
      <p v-if="retireBlocked" class="sr-muted">
        该数字人仍被活跃引用（产物里出镜过）。强制退役后，引用它的产物重跑时会缺参数快照。
      </p>
      <template #footer>
        <Button variant="ghost" @click="retireTarget = null">取消</Button>
        <Button
          v-if="retireBlocked"
          variant="danger"
          :loading="retireMutation.isPending.value"
          @click="submitRetire(true)"
        >
          仍要退役
        </Button>
        <Button
          v-else
          variant="danger"
          :loading="retireMutation.isPending.value"
          @click="submitRetire(false)"
        >
          确认退役
        </Button>
      </template>
    </Dialog>
  </div>
</template>

<style scoped>
.avatars__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sr-space-4);
}

.avatars__filter-field {
  width: 180px;
}

.avatars__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.avatars__table th,
.avatars__table td {
  text-align: left;
  vertical-align: top;
  padding: var(--sr-space-2);
  border-bottom: 1px solid var(--sr-color-border);
}

.avatars__row--expired {
  background: var(--sr-color-danger-weak);
}

.avatars__name {
  display: block;
  font-weight: 600;
}

.avatars__meta {
  display: block;
  color: var(--sr-color-text-muted);
  font-size: 12px;
}

.avatars__form {
  display: flex;
  flex-direction: column;
  gap: var(--sr-space-3);
}

.sr-tag--warn {
  border-color: #f0d79a;
  background: var(--sr-color-warning-weak);
  color: var(--sr-color-warning);
  font-family: var(--sr-font-sans);
}

.sr-tag--expired {
  border-color: #f2b9b9;
  background: var(--sr-color-danger-weak);
  color: var(--sr-color-danger);
  font-family: var(--sr-font-sans);
  font-weight: 600;
}
</style>
